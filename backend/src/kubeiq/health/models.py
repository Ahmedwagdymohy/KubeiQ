"""The health vocabulary every screen uses (status bar, Overview, Cluster Map, alerts).

Two separate facts, never mixed:

- **Connection**: can KubeiQ reach the cluster and read it. "Connected", "Unreachable",
  "No access".
- **Workload health**: of the things that run (Deployments, StatefulSets, DaemonSets, Jobs,
  CronJobs, bare Pods), how many are *failing* (a critical problem) or *degraded* (a warning).
  Counted per workload, from the same detectors Cluster Doctor uses, so "9 failing" means the
  same nine everywhere.
"""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

from kubeiq.collectors.models import Gap

WorkloadStatus = Literal["failing", "degraded"]


class UnhealthyWorkload(BaseModel):
    ref: str  # "Deployment/shop/payment": what Cluster Doctor focuses on
    kind: str
    namespace: str
    name: str
    status: WorkloadStatus
    problem: str  # the incident type, e.g. "CrashLoopBackOff"
    reason: str  # one line: the root cause when rules know it, else what is seen
    # The object that is actually broken when it is not the workload itself, e.g. the Service
    # with the wrong selector in front of a Deployment whose pods run fine.
    broken: str | None = None
    since: datetime | None = None


class WorkloadHealth(BaseModel):
    cluster_id: str
    namespace: str | None = None  # None: everything the caller may read
    total: int = 0
    failing: int = 0
    degraded: int = 0
    healthy: int = 0
    unhealthy: list[UnhealthyWorkload] = Field(default_factory=list)  # failing first
    checked_at: datetime
    gaps: list[Gap] = Field(default_factory=list)  # what could not be read
