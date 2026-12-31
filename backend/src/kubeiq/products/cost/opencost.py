"""Reading an OpenCost that already runs in the cluster (ADR 0061). Detected, never required.

OpenCost knows what the nodes and disks really cost: it reads the cloud's price list with the
account's own terms, and its operator may have given it custom prices. KubeiQ takes those prices
and does its own sums with them, so every page stays one model.

The prices come from OpenCost's metrics page (``/metrics``), the interface it has kept stable
longest. It is read through the API server's service proxy with KubeiQ's own account, so nothing is
exposed and no address is configured.
"""

import re
from dataclasses import dataclass, field
from typing import Any

from kubernetes.client import ApiClient
from kubernetes.client.exceptions import ApiException
from loguru import logger
from pydantic import BaseModel, Field
from urllib3.exceptions import HTTPError

from kubeiq.core.k8s import REQUEST_TIMEOUT

MAX_BYTES = 8 * 2**20  # the metrics page of a very large cluster; more is not read
NAMES = ("opencost", "kubecost-cost-analyzer", "cost-analyzer")
PORTS = (9003,)  # OpenCost's API and metrics port, also inside Kubecost's cost-analyzer
_LINE = re.compile(r"^([a-zA-Z_:][a-zA-Z0-9_:]*)(?:\{(.*)\})?\s+(\S+)(?:\s+\d+)?$")
_LABEL = re.compile(r'([a-zA-Z_][a-zA-Z0-9_]*)="((?:[^"\\]|\\.)*)"')


_DNS = r"^[a-z0-9]([a-z0-9.-]{0,251}[a-z0-9])?$"


class Where(BaseModel):
    """A Service. An admin may type these, and they become part of a path on the API server."""

    namespace: str = Field(min_length=1, max_length=253, pattern=_DNS)
    name: str = Field(min_length=1, max_length=253, pattern=_DNS)
    port: int = Field(ge=1, le=65535)


class Status(BaseModel):
    """What the page says about OpenCost in this cluster."""

    found: bool = False  # an admin confirmed one, and it is there
    used: bool = False
    # Services that look like OpenCost. None is read until an admin confirms it: anyone who may
    # create a Service could otherwise set every price on the page.
    suggested: list[Where] = []
    namespace: str | None = None
    name: str | None = None
    nodes: int = 0  # nodes it gave a price for
    error: str | None = None  # found, and KubeiQ could not read it
    grant: str | None = None  # the command that lets KubeiQ read it


@dataclass(frozen=True)
class NodePrice:
    """One node, per hour, in OpenCost's currency."""

    hourly: float
    cpu_core_hour: float
    memory_gb_hour: float
    gpu_hour: float


@dataclass
class Known:
    nodes: dict[str, NodePrice] = field(default_factory=dict)
    volume_gb_hour: dict[str, float] = field(default_factory=dict)  # by PersistentVolume name


MAX_SUGGESTED = 5
# Where an install by the book puts it. Shown first; still not read until confirmed.
USUAL_NAMESPACES = ("opencost", "kubecost")
READ_ERRORS = (HTTPError, OSError, TimeoutError, ValueError)


def candidates(services: list[dict[str, Any]]) -> list[Where]:
    """Every Service that looks like OpenCost, the usual namespaces first."""
    found: list[Where] = []
    for item in services:
        meta, spec = item.get("metadata") or {}, item.get("spec") or {}
        labels: dict[str, str] = meta.get("labels") or {}
        name = str(meta.get("name") or "")
        known = labels.get("app.kubernetes.io/name") in NAMES or labels.get("app") in NAMES
        if not known and name not in NAMES:
            continue
        for port in spec.get("ports") or []:
            if port.get("port") in PORTS:
                found.append(
                    Where(namespace=str(meta.get("namespace")), name=name, port=port["port"])
                )
                break
    found.sort(key=lambda w: (w.namespace not in USUAL_NAMESPACES, w.namespace, w.name))
    return found[:MAX_SUGGESTED]


def page(api: ApiClient, path: str, most: int = MAX_BYTES) -> str:
    """A metrics page as text, read through the API server with KubeiQ's own account. At most
    ``most`` bytes are read: the body is taken from the connection, never loaded whole."""
    method, url, headers, _, _ = api.param_serialize(
        method="GET",
        resource_path=path,
        header_params={"Accept": "text/plain"},
        auth_settings=["BearerToken"],
    )
    response: Any = api.call_api(
        method, url, header_params=headers, _request_timeout=REQUEST_TIMEOUT
    )
    raw = response.response  # urllib3's, not read yet: the client never preloads
    try:
        if not 200 <= response.status < 300:
            raise ApiException(status=response.status, reason=response.reason)
        data: bytes = raw.read(most, decode_content=True) or b""
    finally:
        raw.release_conn()
    # A page cut short ends in half a line: drop it rather than read a wrong number.
    if len(data) >= most:
        data = data[: data.rfind(b"\n") + 1]
    return data.decode(errors="replace")


def fetch(api: ApiClient, where: Where) -> str:
    """OpenCost's metrics page as text, through the API server."""
    return page(
        api,
        f"/api/v1/namespaces/{where.namespace}/services/{where.name}:{where.port}/proxy/metrics",
    )


def samples(text: str, wanted: tuple[str, ...]) -> list[tuple[str, dict[str, str], float]]:
    """(metric, labels, value) of the lines whose metric is wanted. The rest is skipped, and so
    is anything that is not a finite number."""
    found: list[tuple[str, dict[str, str], float]] = []
    for line in text.splitlines():
        if not line or line[0] == "#" or not line.startswith(wanted):
            continue
        match = _LINE.match(line.strip())
        if not match or match.group(1) not in wanted:
            continue
        try:
            value = float(match[3])
        except ValueError:
            continue
        if value == value and abs(value) != float("inf"):
            found.append((match.group(1), dict(_LABEL.findall(match.group(2) or "")), value))
    return found


def parse(text: str) -> Known:
    """The hourly prices in a metrics page. Lines that are not prices are skipped, and so is
    anything that does not read as a sane number."""
    known = Known()
    parts: dict[str, dict[str, float]] = {}
    for line in text.splitlines():
        if not line or line[0] == "#" or "_hourly_cost" not in line:
            continue
        match = _LINE.match(line.strip())
        if not match:
            continue
        metric, labels, raw = match.group(1), dict(_LABEL.findall(match.group(2) or "")), match[3]
        try:
            value = float(raw)
        except ValueError:
            continue
        if not 0 <= value < 100_000:  # NaN fails this too
            continue
        if metric == "pv_hourly_cost":
            name = labels.get("persistentvolume") or labels.get("volumename")
            if name:
                known.volume_gb_hour[name] = value
        elif metric.startswith("node_") and labels.get("node"):
            parts.setdefault(labels["node"], {})[metric] = value
    for node, found in parts.items():
        total = found.get("node_total_hourly_cost")
        if total is None or total <= 0:
            continue
        known.nodes[node] = NodePrice(
            hourly=total,
            cpu_core_hour=found.get("node_cpu_hourly_cost", 0.0),
            memory_gb_hour=found.get("node_ram_hourly_cost", 0.0),
            gpu_hour=found.get("node_gpu_hourly_cost", 0.0),
        )
    return known


def grant(where: Where) -> str:
    """The command that lets KubeiQ's account read this one service's pages, and nothing else."""
    target = f"{where.name}:{where.port}"
    return (
        f"kubectl -n {where.namespace} create role kubeiq-opencost --verb=get "
        f"--resource=services/proxy --resource-name={target} && "
        f"kubectl -n {where.namespace} create rolebinding kubeiq-opencost "
        "--role=kubeiq-opencost --serviceaccount=kubeiq:kubeiq"
    )


def read(
    api: ApiClient, services: list[dict[str, Any]], confirmed: Where | None, use: bool = True
) -> tuple[Status, Known | None]:
    """Read the prices of the OpenCost an admin confirmed. Never raises: a cluster without one,
    or with one KubeiQ cannot read, is priced by KubeiQ's own table and the page says why."""
    found = candidates(services)
    status = Status(suggested=found)
    if confirmed is None:
        return status, None
    status.namespace, status.name = confirmed.namespace, confirmed.name
    # Compared with all Services, not with the few suggested.
    there = any(
        (s.get("metadata") or {}).get("namespace") == confirmed.namespace
        and (s.get("metadata") or {}).get("name") == confirmed.name
        and any(p.get("port") == confirmed.port for p in (s.get("spec") or {}).get("ports") or [])
        for s in services
    )
    if not there:
        status.error = "The Service an admin confirmed is no longer there"
        return status, None
    status.found = True
    if not use:
        return status, None
    try:
        known = parse(fetch(api, confirmed))
    except ApiException as exc:
        if exc.status in (401, 403):
            status.error = "KubeiQ's account may not read it"
            status.grant = grant(confirmed)
        else:
            status.error = f"It did not answer ({exc.status or 'no reply'})"
        return status, None
    except READ_ERRORS:
        status.error = "It did not answer"
        return status, None
    except Exception:
        # A mistake of KubeiQ's own, or an answer nobody foresaw. It is logged as the error it
        # is, and the cluster is priced from KubeiQ's table: OpenCost never breaks the page.
        logger.exception("Reading OpenCost failed")
        status.error = "KubeiQ could not read its answer"
        return status, None
    if not known.nodes:
        status.error = "It has no node prices yet"
        return status, None
    status.used, status.nodes = True, len(known.nodes)
    return status, known
