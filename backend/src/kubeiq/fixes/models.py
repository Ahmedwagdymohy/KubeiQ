"""API models of Apply Fix."""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, SecretStr

from kubeiq.fixes.live import Owner
from kubeiq.fixes.plan import Ask

FixStatus = Literal["review", "applying", "applied", "failed", "unknown", "undoing", "undone"]
Verdict = Literal["checking", "fixed", "failing", "other", "unknown"]


class ReviewIn(BaseModel):
    incident_id: str = Field(max_length=512)
    # The answer to ``Ask``. It may be a credential, so it is never printed or echoed.
    value: SecretStr | None = None


class ConfirmIn(BaseModel):
    """What the browser may say about a change: yes, and on production the cluster's name."""

    confirm: str | None = Field(default=None, max_length=128)


class Review(BaseModel):
    id: str
    summary: str
    target: str
    namespace: str
    before: str  # the live object as YAML, secrets masked
    after: str  # what the API server would store (a server-side dry run)
    owners: list[Owner]
    warnings: list[str]
    confirm_name: str | None  # production: the name to type
    expires_at: datetime


class FixOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    incident_id: str
    namespace: str
    target: str
    summary: str
    username: str
    status: FixStatus
    applied_at: datetime | None
    detail: str | None
    verdict: Verdict | None
    verdict_detail: str | None
    checked_at: datetime | None
    undone_at: datetime | None
    undone_by: str | None
    can_undo: bool = False


class Offer(BaseModel):
    """What KubeiQ can do about one incident, and what was already done about it."""

    available: bool
    ask: Ask | None = None
    confirm_name: str | None = None
    fixes: list[FixOut]  # newest first, reviews that were never applied left out


class PullIn(ReviewIn):
    """Open the pull request that was previewed: ``digest`` comes from the preview."""

    digest: str = Field(min_length=64, max_length=64)


class PulledOut(BaseModel):
    """A pull request KubeiQ opened for an incident."""

    id: str
    incident_id: str | None
    provider: str
    repo: str
    number: int
    url: str
    title: str
    summary: str
    username: str
    state: str  # open | merged | closed
    created_at: datetime
    merged_at: datetime | None


class PullOffer(BaseModel):
    """Whether an incident's fix can be proposed in Git, and what was proposed already."""

    available: bool
    reason: str | None = None  # why not, when someone could change that
    repo: str | None = None
    provider: str | None = None
    ask: Ask | None = None
    pulls: list[PulledOut]
