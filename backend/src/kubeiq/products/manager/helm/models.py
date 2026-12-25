"""What the Helm pages show."""

from typing import Literal

from pydantic import BaseModel, Field

Storage = Literal["secrets", "configmaps"]
# How Helm's records could be read: all, only in some namespaces, not allowed, or an error.
Readable = Literal["read", "partly", "refused", "failed"]


class Chart(BaseModel):
    """From the ``helm.sh/chart`` label on the release's objects."""

    label: str
    name: str
    version: str | None  # None when the label does not end in a version


class Advice(BaseModel):
    """What is wrong with the last change of a release, and the way out."""

    tone: Literal["critical", "info"]
    title: str
    text: str
    commands: list[str] = Field(default_factory=list)


class Release(BaseModel):
    name: str
    namespace: str
    # "record": Helm's own record was read. "objects": known only from annotations on its objects,
    # so its status and revisions are unknown.
    source: Literal["record", "objects"]
    storage: Storage | None = None
    status: str | None = None  # Helm's word: deployed, failed, pending-upgrade, ...
    revision: int | None = None
    revisions: int | None = None  # how many Helm still keeps
    changed: str | None = None
    charts: list[Chart] = Field(default_factory=list)  # several with subcharts; none: unknown
    advice: Advice | None = None


class ReleaseList(BaseModel):
    releases: list[Release]
    records: Readable
    unchecked: list[str] = Field(default_factory=list)  # kinds that could not be read
    cut: list[str] = Field(default_factory=list)  # what was read only in part


class Revision(BaseModel):
    revision: int
    status: str
    created: str | None
    changed: str | None
    rollback: str | None = None  # the command that goes back to this revision


class ReleaseObject(BaseModel):
    group: str
    version: str
    resource: str
    kind: str
    namespace: str | None
    name: str


class Command(BaseModel):
    label: str
    command: str


class ReleaseDetail(Release):
    records: Readable
    history: list[Revision] = Field(default_factory=list)  # newest first
    more_revisions: int = 0
    objects: list[ReleaseObject] = Field(default_factory=list)
    more_objects: int = 0
    commands: list[Command] = Field(default_factory=list)
    limited: bool = False  # objects were looked for only in the reader's namespaces
    unchecked: list[str] = Field(default_factory=list)
    cut: list[str] = Field(default_factory=list)
