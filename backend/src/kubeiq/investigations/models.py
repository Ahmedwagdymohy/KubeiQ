"""API-facing investigation schemas."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from kubeiq.agent.diagnosis import DiagnosisReport
from kubeiq.core.times import UtcDatetime as UtcDatetime
from kubeiq.memory.models import Recall
from kubeiq.runbooks.models import RunbookShown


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
    from_alert: bool = False  # started by an alert from another tool, not a person


class InvestigationDetail(InvestigationSummary):
    report: DiagnosisReport | None = None
    events: list[EventOut] = []
    # Earlier times of the same problems, by incident, as far as this reader may see them.
    memory: dict[str, Recall] = {}
    # The team's runbooks that fit each incident, found when the report is read (ADR 0058).
    runbooks: dict[str, list[RunbookShown]] = {}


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
