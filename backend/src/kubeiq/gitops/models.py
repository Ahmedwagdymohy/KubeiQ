"""What a GitOps tool delivers to a cluster, as people see it."""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

Tool = Literal["argocd", "flux"]
TOOL_NAMES: dict[str, str] = {"argocd": "Argo CD", "flux": "Flux"}
AppKind = Literal["Application", "Kustomization", "HelmRelease"]
# Whether the cluster holds what Git says. "failed": the tool tried and could not apply it.
Sync = Literal["synced", "out_of_sync", "progressing", "failed", "suspended", "unknown"]
SourceKind = Literal["git", "helm", "oci", "bucket", "unknown"]
Health = Literal["healthy", "progressing", "degraded", "suspended", "missing", "unknown"]


class Source(BaseModel):
    """Where the desired state is kept."""

    kind: SourceKind = "unknown"
    repo: str | None = None  # the address as the tool has it, without credentials
    path: str | None = None
    target: str | None = None  # the branch, tag or version that is followed
    chart: str | None = None
    values_files: list[str] = Field(default_factory=list)


class Delivery(BaseModel):
    """One time the tool applied a revision."""

    revision: str  # a commit id, or a chart version
    at: datetime  # when it finished
    started: datetime | None = None


class Resource(BaseModel):
    """An object the app delivers."""

    kind: str
    namespace: str | None = None
    name: str
    group: str = ""
    sync: Sync = "unknown"
    health: Health | None = None
    message: str | None = None

    @property
    def ref(self) -> str:
        return "/".join(p for p in (self.kind, self.namespace, self.name) if p)


class App(BaseModel):
    tool: Tool
    kind: AppKind
    namespace: str
    name: str
    sync: Sync = "unknown"
    health: Health = "unknown"
    message: str | None = None  # why it is not synced or not healthy, in the tool's words
    source: Source = Field(default_factory=Source)
    revision: str | None = None  # what the cluster holds now
    wanted: str | None = None  # what was tried last, when that differs
    synced_at: datetime | None = None
    target_namespace: str | None = None
    resources: list[Resource] = Field(default_factory=list)
    resources_cut: bool = False  # there were more than are listed
    history: list[Delivery] = Field(default_factory=list)  # newest first

    @property
    def id(self) -> str:
        return f"{self.kind}/{self.namespace}/{self.name}"

    @property
    def drifted(self) -> list[Resource]:
        return [r for r in self.resources if r.sync == "out_of_sync"]


class Owner(BaseModel):
    """What manages one object, and how that app is doing."""

    tool: Tool
    kind: AppKind
    namespace: str
    name: str
    sync: Sync
    health: Health
    message: str | None = None
    repo: str | None = None
    path: str | None = None
    revision: str | None = None
    synced_at: datetime | None = None
    drifted: bool = False  # this very object differs from Git


class State(BaseModel):
    """Everything the tools of one cluster say."""

    tools: list[Tool] = Field(default_factory=list)  # installed, whether or not they deliver
    apps: list[App] = Field(default_factory=list)
    # A tool is installed and KubeiQ's role may not read it: the admin applies the role again.
    forbidden: list[Tool] = Field(default_factory=list)
