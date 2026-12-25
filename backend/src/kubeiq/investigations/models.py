"""API-facing investigation schemas."""

from datetime import UTC, datetime
from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field

from kubeiq.agent.diagnosis import DiagnosisReport


def _as_utc(value: datetime) -> datetime:
    # SQLite returns naive datetimes; everything KubeiQ stores is UTC.
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value


UtcDatetime = Annotated[datetime, AfterValidator(_as_utc)]


class InvestigationRequest(BaseModel):
    cluster_id: str
    namespace: str | None = None


class EventOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    seq: int
    step: str
    status: str
    detail: str | None = None
    created_at: UtcDatetime


class InvestigationSummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    cluster_id: str
    namespace: str | None
    status: str
    created_at: UtcDatetime
    started_at: UtcDatetime | None
    finished_at: UtcDatetime | None
    llm_model: str | None
    healthy: bool | None
    incident_count: int
    summary: str | None
    severity: str | None
    error: str | None
    tokens: int | None = None  # model tokens this run used


class InvestigationDetail(InvestigationSummary):
    report: DiagnosisReport | None = None
    events: list[EventOut] = []


class ChatQuestion(BaseModel):
    incident_id: str
    message: str = Field(min_length=1, max_length=2000)


class ChatMessageOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    role: Literal["user", "assistant"]
    author: str | None
    content: str
    model: str | None = None  # which model answered
    fell_back: bool = False  # in place of the one chosen for this
    created_at: UtcDatetime


class ChatThread(BaseModel):
    ai_enabled: bool  # follow-up questions need an AI model
    messages: list[ChatMessageOut]
