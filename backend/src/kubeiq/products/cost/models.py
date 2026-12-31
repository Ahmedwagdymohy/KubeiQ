"""What Cluster Cost's API returns. Money is a monthly run-rate in the price sheet's currency:
what a month costs if the cluster stays as it is now (730 hours)."""

from typing import Literal

from pydantic import BaseModel, Field

from kubeiq.core.times import UtcDatetime
from kubeiq.products.cost.opencost import Status as OpenCost
from kubeiq.products.cost.prices import Basis, PriceSheet, TableInfo

Group = Literal["namespace", "workload", "label", "node"]
# "mixed": the row's money rests on more than one kind of price.
RowBasis = Literal["list", "generic", "custom", "opencost", "mixed"]
Source = Literal["kubeiq", "opencost"]


class Row(BaseModel):
    """One line of a breakdown."""

    key: str
    name: str
    namespace: str | None = None
    kind: str | None = None
    monthly: float
    cpu_monthly: float = 0
    memory_monthly: float = 0
    gpu_monthly: float = 0
    storage_monthly: float = 0
    network_monthly: float = 0  # load balancers
    cpu_request: float = 0  # cores
    cpu_usage: float | None = None
    memory_request: float = 0  # bytes
    memory_usage: float | None = None
    pods: int = 0
    basis: RowBasis = "generic"


class NodeRow(BaseModel):
    name: str
    instance: str | None
    region: str | None
    provider: str | None
    spot: bool
    basis: Basis
    cores: float
    memory: float
    gpus: float
    monthly: float
    idle_monthly: float
    pods: int
    cpu_requested: float
    memory_requested: float


class Report(BaseModel):
    cluster_id: str
    at: UtcDatetime
    currency: str
    source: Source = "kubeiq"  # "opencost": node prices come from the OpenCost in the cluster
    opencost: OpenCost = Field(default_factory=OpenCost)
    group: Group
    label: str | None = None
    # False: the reader sees some namespaces only, so there are no cluster totals and no nodes.
    whole: bool
    monthly: float  # everything in view
    compute_monthly: float | None = None
    storage_monthly: float = 0
    network_monthly: float = 0
    idle_monthly: float | None = None
    idle_share: float | None = None  # of compute, 0 to 1
    # How much of the money in view rests on each kind of price, 0 to 1.
    accuracy: dict[str, float] = Field(default_factory=dict)
    metrics: bool  # usage was measured; False: prices rest on requests alone
    gaps: dict[str, str] = Field(default_factory=dict)
    rows: list[Row]
    nodes: list[NodeRow] = Field(default_factory=list)
    prices_updated: str
    notes: list[str] = Field(default_factory=list)


class ClusterTotal(BaseModel):
    cluster_id: str
    name: str
    monthly: float | None = None
    idle_monthly: float | None = None
    idle_share: float | None = None
    nodes: int | None = None
    basis: RowBasis | None = None
    source: Source = "kubeiq"
    error: str | None = None  # why this cluster has no number


class Fleet(BaseModel):
    currency: str
    monthly: float
    idle_monthly: float
    clusters: list[ClusterTotal]
    prices_updated: str


class Point(BaseModel):
    day: str  # YYYY-MM-DD, UTC
    cost: float  # what the hours KubeiQ saw that day cost
    hours: float  # how many of its 24 hours KubeiQ saw
    idle: float | None = None


class Trend(BaseModel):
    currency: str
    points: list[Point]


class PricesOut(BaseModel):
    sheet: PriceSheet
    table: TableInfo
    shipped: TableInfo
