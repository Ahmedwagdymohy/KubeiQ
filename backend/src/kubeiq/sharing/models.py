"""What a public link shows, and what its owner sees of it."""

from typing import Literal

from pydantic import BaseModel, Field

from kubeiq.core.times import UtcDatetime
from kubeiq.investigations.report import Fact, TimelineEntry

MAX_DAYS = 30


class SharedEvidence(BaseModel):
    kind: Literal["log", "event", "status", "spec"]
    ref: str
    title: str
    text: str


class SharedIssue(BaseModel):
    """An ``IssueReport`` for a stranger. A field that is not named here does not leave: no
    commands, no Team Memory, nobody's name."""

    title: str
    workload: str
    kind: str
    namespace: str | None
    severity: str
    confidence: int
    since: str | None
    recurrence: str | None
    state: str | None
    root_cause: str
    explanation: str
    evidence: list[SharedEvidence]
    fix_steps: list[str]
    prevention: str | None
    impact: list[str]
    affected: list[str]


class SharedReport(BaseModel):
    """The copy that is stored when the link is made."""

    title: str
    single: bool
    made: str
    facts: list[Fact]
    summary: str
    timeline: list[TimelineEntry]
    timeline_note: str | None
    issues: list[SharedIssue]
    left_out: int = 0  # issues over the limit


class OpenedReport(SharedReport):
    expires_at: UtcDatetime


class OpenIn(BaseModel):
    token: str = Field(max_length=1000)


class ShareIn(BaseModel):
    incident_id: str | None = Field(default=None, max_length=512)  # None: all of it
    days: Literal[1, 7, 30] = 7  # there is no "never"; the most is MAX_DAYS


class ShareOut(BaseModel):
    id: str
    title: str
    investigation_id: str
    incident_id: str | None
    created_by: str
    created_at: UtcDatetime
    expires_at: UtcDatetime
    last_opened_at: UtcDatetime | None
    works: bool  # False: its creator may no longer read the investigation


class ShareCreated(ShareOut):
    token: str  # shown once


class SharesOut(BaseModel):
    enabled: bool
    items: list[ShareOut]  # the caller's own; everybody's for admins
