"""What people see of an earlier incident."""

from typing import Literal

from pydantic import BaseModel, Field

from kubeiq.changes.models import ChangeDetail
from kubeiq.core.times import UtcDatetime

# fixed:   the evidence points at one change: it can fix this, the pods run it, and it went away.
# changed: things changed before it went away, and none can be singled out.
# removed: the workload is gone or was scaled to zero. Nothing was fixed.
# unknown: no change was seen that explains it.
Outcome = Literal["fixed", "changed", "removed", "unknown"]

MAX_NOTE = 500


class MemorySettings(BaseModel):
    # How long earlier incidents and AI conclusions are kept. 0 keeps none.
    days: int = Field(default=365, ge=0, le=3650)


class Step(BaseModel):
    """A change made while the incident was open."""

    ref: str
    namespace: str | None  # None: a cluster-wide object; only for who may read all of it
    at: UtcDatetime
    since: UtcDatetime | None = None  # only known to be between ``since`` and ``at``
    title: str  # "The memory limit of app went from 256Mi to 512Mi"
    how: str  # "raising the memory limit of app to 512Mi"
    details: list[ChangeDetail] = Field(default_factory=list)
    by: str | None = None  # the KubeiQ user, when it went through KubeiQ
    via: str | None = None  # otherwise the tool that wrote it
    fixed_it: bool = False


class Episode(BaseModel):
    """One earlier time, as far as the reader may see it."""

    id: str
    cluster_id: str
    namespace: str | None
    workload: str
    started_at: UtcDatetime
    resolved_at: UtcDatetime
    outcome: Outcome
    came_back: bool
    summary: str  # "Fixed by raising the memory limit of app to 512Mi"
    steps: list[Step] = Field(default_factory=list)
    note: str | None = None  # untrusted text a person wrote
    note_by: str | None = None
    note_at: UtcDatetime | None = None
    can_edit: bool = False


class Elsewhere(BaseModel):
    """The same problem on a workload of the same name somewhere else. A weaker hint."""

    text: str
    episode: Episode


class Recall(BaseModel):
    """What earlier times of a problem say. A hint: it never changes the confidence."""

    times: int  # resolved before this one
    text: str | None  # "Seen 3 times before. Last fixed on 12 Nov by ..."
    episodes: list[Episode] = Field(default_factory=list)  # newest first, a few
    elsewhere: list[Elsewhere] = Field(default_factory=list)


class NoteIn(BaseModel):
    note: str = Field(max_length=MAX_NOTE)  # empty removes it


class RuleCandidate(BaseModel):
    """An AI conclusion that keeps coming back for one problem."""

    cluster_id: str
    cluster: str
    workload: str
    signature: str
    type: str
    reason: str
    conclusion: str
    times: int  # separate times of the problem that ended in this conclusion
    asked: int  # separate times the AI looked at it at all
    first_at: UtcDatetime
    last_at: UtcDatetime
    confidence: int  # the average the AI gave
    fix: list[str] = Field(default_factory=list)
    evidence: list[str] = Field(default_factory=list)
    others: list[str] = Field(default_factory=list)  # what it concluded the other times
    resolved: str | None = None  # how this problem last went away
    text: str = ""  # all of it as Markdown, to paste into an issue


class DismissIn(BaseModel):
    cluster_id: str = Field(min_length=1, max_length=512)
    signature: str = Field(min_length=1, max_length=64)
