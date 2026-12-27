"""Watch settings and the incidents it keeps."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from kubeiq.changes.models import Change
from kubeiq.investigations.models import UtcDatetime
from kubeiq.memory.models import Episode, Recall


class WatchSettings(BaseModel):
    enabled: bool = True
    interval_minutes: int = Field(default=5, ge=1, le=1440)
    # Off by default: scans run all day, so a model here spends money with nobody watching.
    # When on, the model looks once at each new incident the rules cannot explain.
    use_model: bool = False


class WatchStatus(WatchSettings):
    last_scan: UtcDatetime | None = None
    model_available: bool = False


class IncidentOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    cluster_id: str
    namespace: str | None
    workload: str
    type: str
    severity: str
    title: str
    root_cause: str
    command: str | None
    source: Literal["rules", "ai"]
    status: Literal["open", "resolved"]
    first_seen: UtcDatetime
    last_seen: UtcDatetime
    resolved_at: UtcDatetime | None
    recurrence: int
    # What changed before it started, most likely first: only what the reader may see.
    changes: list[Change] = Field(default_factory=list)
    # Team Memory: earlier times of the same problem, and how this one ended once it is resolved.
    memory: Recall | None = None
    resolution: Episode | None = None
