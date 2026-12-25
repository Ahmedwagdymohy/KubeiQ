"""What protects a workload's traffic, as far as the cluster's objects tell."""

from typing import Literal

from pydantic import BaseModel, Field

# none: no policy selects it, so everything is allowed. open: one does, and allows everything.
# partial: only some of its pods are selected. exempt: policies do not cover host-network pods.
Traffic = Literal["denied", "limited", "open", "none", "partial", "exempt", "unknown"]
MtlsState = Literal["strict", "permissive", "disabled", "partial", "outside", "unknown"]
Enforcement = Literal["enforced", "not_enforced", "unknown"]

UNPROTECTED: tuple[Traffic, ...] = ("none", "open", "partial")


class Direction(BaseModel):
    state: Traffic
    policies: list[str] = Field(default_factory=list)  # names of those that select it
    note: str | None = None  # why it is not known, or what to add


class Mtls(BaseModel):
    """Whether the workload refuses plain text. outside: it is not part of the mesh."""

    state: MtlsState
    source: str | None = None  # what sets it: "workload", "namespace", "mesh" or "default"
    note: str | None = None


class WorkloadCoverage(BaseModel):
    kind: str
    name: str
    namespace: str
    ingress: Direction
    egress: Direction
    mtls: Mtls | None = None  # None: the cluster has no Istio

    @property
    def ref(self) -> str:
        return f"{self.kind}/{self.namespace}/{self.name}"


class NetworkCoverage(BaseModel):
    enforcement: Enforcement = "unknown"  # whether the network plugin applies policies at all
    plugin: str | None = None
    enforcement_note: str | None = None
    policies: int = 0
    calico: bool = False
    istio: bool = False
    workloads: list[WorkloadCoverage] = Field(default_factory=list)
    missing: list[str] = Field(default_factory=list)  # what could not be read, in plain words
