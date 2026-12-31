"""A rollout and what KubeiQ concluded about it."""

from typing import Literal

from pydantic import BaseModel

from kubeiq.changes.models import ChangeDetail, ChangeSource
from kubeiq.investigations.models import UtcDatetime

# watching: not decided yet. inconclusive: KubeiQ could not tell, and says why.
Verdict = Literal["watching", "healthy", "regressed", "inconclusive"]


class RolloutOut(BaseModel):
    id: str
    cluster_id: str
    namespace: str
    workload: str  # "Deployment/shop/web"
    at: UtcDatetime  # when the new version was rolled out
    verdict: Verdict
    detail: str | None  # why, in one or two sentences
    title: str  # what changed: "The image went from 1.4.2 to 1.5.0"
    details: list[ChangeDetail]
    via: str | None  # the tool that wrote it
    source: ChangeSource | None  # the GitOps app, commit and pull request behind it
    decided_at: UtcDatetime | None
