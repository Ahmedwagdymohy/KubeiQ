"""Cluster Map data model: resources as nodes, relations as edges."""

from datetime import datetime

from pydantic import BaseModel, Field

from kubeiq.collectors.models import Gap
from kubeiq.health.models import WorkloadHealth
from kubeiq.relations.models import Edge, Status


class MapNode(BaseModel):
    id: str  # resource ref, e.g. "Pod/shop/api-7f9c-abcde"
    kind: str
    name: str
    namespace: str | None = None
    status: Status = "healthy"
    reason: str | None = None  # one-line cause, from detectors when known
    investigate: str | None = None  # workload ref Cluster Doctor should focus on
    facts: dict[str, str] = Field(default_factory=dict)
    labels: dict[str, str] = Field(default_factory=dict)


class ClusterMap(BaseModel):
    cluster_id: str
    namespace: str | None
    collected_at: datetime
    nodes: list[MapNode] = Field(default_factory=list)
    edges: list[Edge] = Field(default_factory=list)
    counts: dict[Status, int] = Field(default_factory=dict)  # per object on the map
    # Per workload, counted like every other screen (kubeiq.health): the headline figure.
    workloads: WorkloadHealth | None = None
    gaps: list[Gap] = Field(default_factory=list)
