"""What Upgrade Advisor reports."""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

# "blocker": the upgrade breaks it. "warning": it works on the target and stops later, or needs a
# look. "info": worth knowing. "ok": checked and fine.
Level = Literal["blocker", "warning", "info", "ok"]


class Writer(BaseModel):
    """Who wrote an object with an API version that is going away."""

    manager: str  # as managedFields names it: "helm", "kubectl-client-side-apply", "argocd-..."
    api_version: str
    at: datetime | None = None


class ApiFinding(BaseModel):
    level: Level
    kind: str
    namespace: str | None = None
    name: str
    api_version: str  # the one that is going away
    removed_in: str  # "1.25"
    replacement: str | None
    writers: list[Writer] = Field(default_factory=list)
    advice: str
    command: str | None = None


class ApiCall(BaseModel):
    """A removed or deprecated API that something called since the API server started. The
    server records that it happened, not how often or by whom."""

    level: Level
    api_version: str
    resource: str
    removed_in: str | None  # None: deprecated, with no removal announced
    replacement: str | None = None


class AddonFinding(BaseModel):
    level: Level
    id: str
    name: str
    version: str | None  # from the image tag
    image: str
    where: str  # "Deployment/kube-system/cluster-autoscaler"
    summary: str
    link: str | None = None  # where the rule is written; None when KubeiQ has no rule for it


class NodeFinding(BaseModel):
    level: Level
    summary: str
    nodes: list[str] = Field(default_factory=list)  # at most 20 named
    count: int = 0


class Support(BaseModel):
    provider: str | None = None  # "Amazon EKS"; None: not a managed service KubeiQ knows
    level: Level = "info"
    summary: str
    standard_until: str | None = None
    extended_until: str | None = None
    extra_per_month: float | None = None  # USD, for this cluster while in extended support
    link: str | None = None
    as_of: str | None = None  # the month the dates and prices are from; they may have changed


class Unknown(BaseModel):
    """Something the advisor could not check, and why. Never hidden."""

    what: str
    why: str


class UpgradeReport(BaseModel):
    cluster_id: str
    current: str  # "1.31"
    current_full: str  # "v1.31.4-eks-..."
    target: str  # "1.32"
    targets: list[str]  # what can be asked for
    ready: bool  # no blockers found, and nothing important left unchecked
    apis: list[ApiFinding] = Field(default_factory=list)
    api_calls: list[ApiCall] = Field(default_factory=list)
    addons: list[AddonFinding] = Field(default_factory=list)
    nodes: list[NodeFinding] = Field(default_factory=list)
    support: Support
    unknown: list[Unknown] = Field(default_factory=list)
    # How far KubeiQ's own tables go, so nobody reads silence as "fine".
    apis_cover: str
    data_checked: str  # the day the list was read against ``apis_source``
    apis_source: str = ""
    scanned_objects: int = 0
    truncated: bool = False  # the list of findings is cut; what was not read is in ``unknown``
