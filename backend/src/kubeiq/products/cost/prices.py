"""What things cost per hour (ADR 0060): the public price table KubeiQ ships, and the price sheet
an admin fills in.

Every price is an estimate from list prices or from the admin's own numbers. None of it is read
from a cloud bill, and every number that leaves here says which of the two it rests on.
"""

import gzip
import io
import json
import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator
from sqlalchemy.ext.asyncio import AsyncSession

from kubeiq.products.cost.opencost import NodePrice
from kubeiq.settings import repository

KEY = "cost"
TABLE_KEY = "cost_prices"  # a newer price table an admin loaded, in place of the shipped one
ASSET = Path(__file__).parent / "assets" / "prices.json.gz"
HOURS_PER_MONTH = 730.0
MAX_TABLE_BYTES = 8 * 2**20  # unpacked
MAX_TABLE_PRICES = 400_000

# How a price was found. "list": the public on-demand price of this instance type and region.
# "generic": per core and per GB rates, because the node is not in the table. "custom": the admin's
# own price sheet. "opencost": read from the cluster's OpenCost.
Basis = Literal["list", "generic", "custom", "opencost"]
Provider = Literal["aws", "azure", "gcp"]

_INSTANCE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_CURRENCY = re.compile(r"^[A-Z]{3}$")
_LABELS = ("node.kubernetes.io/instance-type", "beta.kubernetes.io/instance-type")
_REGIONS = ("topology.kubernetes.io/region", "failure-domain.beta.kubernetes.io/region")
_PROVIDERS: dict[str, Provider] = {"aws": "aws", "azure": "azure", "gce": "gcp"}
# Labels the clouds and Karpenter put on nodes that can be taken away at any time.
_SPOT: dict[str, set[str]] = {
    "karpenter.sh/capacity-type": {"spot"},
    "eks.amazonaws.com/capacityType": {"SPOT"},
    "cloud.google.com/gke-spot": {"true"},
    "cloud.google.com/gke-preemptible": {"true"},
    "kubernetes.azure.com/scalesetpriority": {"spot"},
    "node.kubernetes.io/lifecycle": {"spot"},
}


class PriceSheet(BaseModel):
    """The admin's prices, in ``currency``. The defaults are OpenCost's own default rates, so a
    cluster KubeiQ knows nothing about gets the number OpenCost would give it."""

    currency: str = "USD"
    # List prices are in US dollars: one dollar is this much of ``currency``.
    usd_rate: float = Field(default=1.0, gt=0, le=1_000_000)
    # "auto": list price where the node is known, these rates elsewhere. "custom": always these.
    mode: Literal["auto", "custom"] = "auto"
    cpu_core_hour: float = Field(default=0.031611, ge=0, le=1000)
    memory_gb_hour: float = Field(default=0.004237, ge=0, le=1000)
    gpu_hour: float = Field(default=0.95, ge=0, le=10_000)
    storage_gb_month: float = Field(default=0.04, ge=0, le=1000)
    load_balancer_hour: float = Field(default=0.025, ge=0, le=1000)
    # Percent off the list price: what was negotiated, and what spot nodes cost less.
    discount: float = Field(default=0, ge=0, le=95)
    spot_discount: float = Field(default=60, ge=0, le=95)
    # Per hour for an instance type and per GB a month for a storage class, whatever the table
    # says.
    instances: dict[str, float] = Field(default_factory=dict, max_length=500)
    storage_classes: dict[str, float] = Field(default_factory=dict, max_length=200)
    # Take node and disk prices from an OpenCost that runs in the cluster (ADR 0061).
    opencost: bool = True

    @field_validator("currency")
    @classmethod
    def _code(cls, value: str) -> str:
        value = value.strip().upper()
        if not _CURRENCY.fullmatch(value):
            raise ValueError("Use a three-letter currency code, for example USD or EUR")
        return value

    @field_validator("instances", "storage_classes")
    @classmethod
    def _named(cls, value: dict[str, float]) -> dict[str, float]:
        for name, price in value.items():
            if not _INSTANCE.fullmatch(name):
                raise ValueError(f"'{name[:64]}' is not a valid name")
            if not 0 <= price <= 100_000:
                raise ValueError(f"The price of {name} must be between 0 and 100000")
        return value


class TableInfo(BaseModel):
    updated: str  # the day the list prices were read
    prices: int
    loaded: bool  # an admin loaded it; False: the one this version shipped with
    providers: dict[str, int]  # regions per cloud


@dataclass(frozen=True)
class PriceTable:
    updated: str
    instances: dict[str, dict[str, dict[str, float]]]  # provider -> region -> type -> USD an hour
    loaded: bool = False

    def price(self, provider: str | None, region: str | None, instance: str | None) -> float | None:
        if not provider or not region or not instance:
            return None
        return self.instances.get(provider, {}).get(region, {}).get(instance)

    def info(self) -> TableInfo:
        return TableInfo(
            updated=self.updated,
            prices=sum(len(t) for regions in self.instances.values() for t in regions.values()),
            loaded=self.loaded,
            providers={name: len(regions) for name, regions in self.instances.items()},
        )


class TableError(ValueError):
    pass


def parse_table(data: bytes, loaded: bool = False) -> PriceTable:
    """Read a price table, packed or not. Everything in it is checked: an admin may load one."""
    try:
        if data[:2] == b"\x1f\x8b":
            with gzip.GzipFile(fileobj=io.BytesIO(data)) as packed:
                data = packed.read(MAX_TABLE_BYTES + 1)
        if len(data) > MAX_TABLE_BYTES:
            raise TableError("This price table is too large")
        doc = json.loads(data)
    except (OSError, EOFError, ValueError) as exc:
        if isinstance(exc, TableError):
            raise
        raise TableError("This is not a KubeiQ price table") from None
    if not isinstance(doc, dict) or doc.get("version") != 1 or doc.get("currency") != "USD":
        raise TableError("This is not a KubeiQ price table (version 1, in USD)")
    updated = str(doc.get("updated") or "")
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", updated):
        raise TableError("The price table does not say when it was made")
    instances: dict[str, dict[str, dict[str, float]]] = {}
    count = 0
    source = doc.get("instances")
    for provider, regions in (source if isinstance(source, dict) else {}).items():
        if provider not in ("aws", "azure", "gcp") or not isinstance(regions, dict):
            continue
        for region, types in regions.items():
            if not isinstance(types, dict) or not _INSTANCE.fullmatch(str(region)):
                continue
            kept = {
                str(name): float(price)
                for name, price in types.items()
                if isinstance(price, int | float)
                and 0 < price < 100_000
                and _INSTANCE.fullmatch(str(name))
            }
            count += len(kept)
            if count > MAX_TABLE_PRICES:
                raise TableError("This price table is too large")
            if kept:
                instances.setdefault(provider, {})[str(region)] = kept
    if not count:
        raise TableError("This price table has no prices")
    return PriceTable(updated=updated, instances=instances, loaded=loaded)


@lru_cache
def shipped() -> PriceTable:
    return parse_table(ASSET.read_bytes())


_loaded: PriceTable | None = None
_loaded_checked = False


async def table(session: AsyncSession) -> PriceTable:
    """The table an admin loaded if it is newer than the shipped one, else the shipped one."""
    global _loaded, _loaded_checked
    if not _loaded_checked:
        _loaded_checked = True
        stored = await repository.get_value(session, TABLE_KEY)
        _loaded = None
        if stored and isinstance(stored.get("table"), dict):
            try:
                _loaded = parse_table(json.dumps(stored["table"]).encode(), loaded=True)
            except TableError:
                _loaded = None
    if _loaded is not None and _loaded.updated >= shipped().updated:
        return _loaded
    return shipped()


async def load_table(session: AsyncSession, data: bytes) -> PriceTable:
    global _loaded, _loaded_checked
    parsed = parse_table(data, loaded=True)
    doc = {"version": 1, "currency": "USD", "updated": parsed.updated}
    await repository.put_value(
        session, TABLE_KEY, {"table": {**doc, "instances": parsed.instances}}
    )
    _loaded, _loaded_checked = parsed, True
    return parsed


async def forget_table(session: AsyncSession) -> None:
    global _loaded, _loaded_checked
    await repository.put_value(session, TABLE_KEY, {})
    _loaded, _loaded_checked = None, True


def forget_cache() -> None:
    """For tests, and after a workspace reset."""
    global _loaded, _loaded_checked
    _loaded, _loaded_checked = None, False


async def sheet(session: AsyncSession) -> PriceSheet:
    stored = await repository.get_value(session, KEY) or {}
    try:
        return PriceSheet.model_validate(stored.get("sheet") or {})
    except ValueError:
        return PriceSheet()


async def save_sheet(session: AsyncSession, value: PriceSheet) -> None:
    stored = await repository.get_value(session, KEY) or {}
    await repository.put_value(session, KEY, {**stored, "sheet": value.model_dump(mode="json")})


@dataclass(frozen=True)
class NodeRates:
    """One node's price, split over what it offers so that a pod can be charged its share."""

    hourly: float
    cpu_core_hour: float
    memory_gb_hour: float
    gpu_hour: float
    basis: Basis
    spot: bool
    instance: str | None
    region: str | None
    provider: Provider | None


def provider_of(node: dict[str, Any]) -> Provider | None:
    provider_id = str((node.get("spec") or {}).get("providerID") or "")
    return _PROVIDERS.get(provider_id.partition("://")[0])


def is_spot(labels: dict[str, str]) -> bool:
    return any(labels.get(key) in values for key, values in _SPOT.items())


def _first(labels: dict[str, str], keys: tuple[str, ...]) -> str | None:
    return next((labels[k] for k in keys if labels.get(k)), None)


def node_rates(
    node: dict[str, Any],
    cores: float,
    memory_gb: float,
    gpus: float,
    prices: PriceTable,
    rates: PriceSheet,
    known: NodePrice | None = None,
) -> NodeRates:
    """What this node costs an hour, in the sheet's currency, and how the price is split.

    A node with one price for the whole machine is split the way OpenCost does it: in proportion
    to what its cores, memory and GPUs would cost at the per-resource rates. ``known`` is what
    the OpenCost in the cluster says this node costs: it wins over the table, and the admin's own
    prices win over it.
    """
    labels: dict[str, str] = (node.get("metadata") or {}).get("labels") or {}
    instance, region, provider = (
        _first(labels, _LABELS),
        _first(labels, _REGIONS),
        provider_of(node),
    )
    spot = is_spot(labels)
    generic = cores * rates.cpu_core_hour + memory_gb * rates.memory_gb_hour + gpus * rates.gpu_hour
    hourly: float | None = None
    basis: Basis = "generic"
    if instance and instance in rates.instances:
        hourly, basis = rates.instances[instance], "custom"
    elif rates.mode == "custom":
        hourly, basis = generic, "custom"
    elif known is not None:
        hourly, basis = known.hourly * rates.usd_rate, "opencost"
    else:
        listed = prices.price(provider, region, instance)
        if listed is not None:
            hourly, basis = listed * rates.usd_rate * (1 - rates.discount / 100), "list"
    if hourly is None:
        hourly = generic
    if spot and basis not in ("custom", "opencost"):  # OpenCost already knows a spot node's price
        hourly *= 1 - rates.spot_discount / 100
    cpu, memory, gpu = rates.cpu_core_hour, rates.memory_gb_hour, rates.gpu_hour
    if basis == "opencost" and known is not None and known.cpu_core_hour + known.memory_gb_hour > 0:
        cpu, memory, gpu = known.cpu_core_hour, known.memory_gb_hour, known.gpu_hour
    split = cores * cpu + memory_gb * memory + gpus * gpu
    share = hourly / split if split > 0 else 0.0
    return NodeRates(
        hourly=hourly,
        cpu_core_hour=cpu * share,
        memory_gb_hour=memory * share,
        gpu_hour=gpu * share,
        basis=basis,
        spot=spot,
        instance=instance,
        region=region,
        provider=provider,
    )


def storage_gb_hour(storage_class: str | None, rates: PriceSheet) -> float:
    month = rates.storage_classes.get(storage_class or "", rates.storage_gb_month)
    return month / HOURS_PER_MONTH
