"""Notification settings. Secret fields of channels are encrypted and never returned."""

import uuid
from typing import Any, Literal

from pydantic import BaseModel, Field

ChannelType = Literal["slack", "teams", "discord", "telegram", "webhook", "email"]
RuleId = Literal[
    "cluster.unreachable",
    "cluster.no_access",
    "workload.failing",
    "node.not_ready",
    "investigation.critical",
    "event.reason",
    "plan.limit",
    "alert.diagnosed",
    "security.new",
    "runtime.alert",
    "autofix.acted",
    "cost.budget",
    "cost.anomaly",
    "cost.digest",
    "cost.revert",
    "cost.sleep",
    "cost.stuck",
    "rollout.regressed",
    "rollout.healthy",
    "security.digest",
]
# Said whatever rules are chosen: whoever turns automatic fixes on is told what they do (ADR 0070).
ALWAYS: frozenset[str] = frozenset({"autofix.acted"})
RULES: list[tuple[str, str]] = [
    ("cluster.unreachable", "A cluster becomes unreachable, and when it is back"),
    ("cluster.no_access", "KubeiQ loses read access to a cluster"),
    ("workload.failing", "A workload keeps failing: the root cause, the fix, and when it is back"),
    ("node.not_ready", "A node is NotReady"),
    ("investigation.critical", "Cluster Doctor finds a critical issue"),
    ("event.reason", "A warning event with one of the chosen reasons"),
    ("plan.limit", "The plan's user, project or cluster limit is reached"),
    ("alert.diagnosed", "An alert from another tool was diagnosed (Alert Intake)"),
    ("security.new", "A security scan finds something new and critical, once per scan"),
    ("runtime.alert", "Falco reports something critical at runtime (Alert Intake)"),
    ("cost.budget", "A cost budget is nearly used, on course to be exceeded, or exceeded"),
    ("cost.anomaly", "A cluster or namespace costs clearly more a day than last week"),
    ("cost.digest", "Once a week: what each cluster cost, what is idle and what could be saved"),
    ("cost.revert", "KubeiQ took a right-sizing change back"),
    ("cost.sleep", "A sleep schedule put its namespace to sleep for the first time"),
    (
        "cost.stuck",
        "KubeiQ could not take a right-sizing change back, or could not wake a namespace",
    ),
    ("rollout.regressed", "A rollout made a workload worse: what changed and the commit behind it"),
    ("rollout.healthy", "A rollout finished and the workload stayed healthy"),
    ("security.digest", "Once a week, the five security fixes that close the most, per cluster"),
]
# Fields that hold credentials, per channel type: stored encrypted, shown as "configured".
SECRET_FIELDS: dict[str, set[str]] = {
    "slack": {"url"},
    "teams": {"url"},
    "discord": {"url"},
    "telegram": {"token"},
    "webhook": {"url", "secret"},
    "email": {"password"},
}
REQUIRED: dict[str, set[str]] = {
    "slack": {"url"},
    "teams": {"url"},
    "discord": {"url"},
    "telegram": {"token", "chat_id"},
    "webhook": {"url"},
    "email": {"host", "sender", "to"},
}


class ChannelIn(BaseModel):
    id: str | None = None  # None: a new channel
    name: str = Field(min_length=1, max_length=60)
    type: ChannelType
    enabled: bool = True
    # url, token, chat_id, secret, host, port, username, password, sender, to, starttls.
    # A secret field left out (or null) keeps the saved value.
    config: dict[str, Any] = Field(default_factory=dict)


class ChannelOut(BaseModel):
    id: str
    name: str
    type: ChannelType
    enabled: bool
    config: dict[str, Any]  # without secrets
    secrets: list[str]  # which secret fields are configured
    last_error: str | None = None  # why the last message did not go out


DEFAULT_RULES: list[RuleId] = [
    "cluster.unreachable",
    "cluster.no_access",
    "workload.failing",
    "node.not_ready",
    "investigation.critical",
    "security.new",
    "cost.stuck",  # KubeiQ changed a cluster and cannot change it back: never silent
    "rollout.regressed",
]


class Rules(BaseModel):
    enabled: list[RuleId] = Field(default_factory=lambda: list(DEFAULT_RULES))
    failing_minutes: int = Field(default=5, ge=1, le=1440)
    event_reasons: list[str] = Field(
        default_factory=lambda: ["OOMKilling", "FailedMount", "Evicted"]
    )
    cooldown_minutes: int = Field(default=60, ge=5, le=10080)
    quiet_start: int | None = Field(default=None, ge=0, le=23)  # hour, UTC
    quiet_end: int | None = Field(default=None, ge=0, le=23)
    # Off by default: it costs model calls with nobody watching (notifications/sentence.py).
    ai_summary: bool = False


class NotificationsOut(BaseModel):
    channels: list[ChannelOut]
    rules: Rules
    available: list[dict[str, str]]


class ClusterAlerts(BaseModel):
    """Per cluster: None means every channel / every enabled rule."""

    channels: list[str] | None = None
    events: list[RuleId] | None = None


class Alert(BaseModel):
    key: str  # what it is about, e.g. "workload.failing:c1:shop/Deployment/web"
    rule: RuleId
    cluster_id: str | None
    cluster: str | None
    title: str
    text: str
    link: str | None = None
    resolved: bool = False
    ai_summary: str | None = None  # one sentence from the model, when an admin turned it on
    ai_model: str | None = None  # which model wrote it
    ai_fell_back: bool = False  # in place of the one chosen for this

    @property
    def body(self) -> str:
        """The text with the AI sentence, which always says that it is one."""
        if not self.ai_summary:
            return self.text
        who = f"AI ({self.ai_model})" if self.ai_fell_back else "AI"
        return f"{self.text}\n{who}: {self.ai_summary}"


def failing_key(cluster_id: str, workload: str) -> str:
    """The alert key of a failing workload (``Deployment/shop/web``), the same for Watch and
    Alert Intake, so one does not repeat what the other already said."""
    parts = workload.split("/")
    namespace = parts[1] if len(parts) == 3 else ""
    return f"workload.failing:{cluster_id}:{namespace}/{parts[0]}/{parts[-1]}"


def new_id() -> str:
    return uuid.uuid4().hex[:12]
