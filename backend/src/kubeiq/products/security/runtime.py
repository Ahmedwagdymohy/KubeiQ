"""Runtime alerts: what Falco reported about a cluster, as Alert Intake stored it (ADR 0035).

They are not findings of a scan and do not count in the score: something happened, at a time. The
only thing added here is which workload the pod belongs to, from the last scan.
"""

from collections.abc import Iterable
from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field

from kubeiq.core.times import UtcDatetime
from kubeiq.db.models import AlertSource, IntakeAlert
from kubeiq.intake import service as intake
from kubeiq.intake.match import about
from kubeiq.intake.models import AlertOut
from kubeiq.intake.triage import Triage
from kubeiq.products.security.models import Severity, Target

# Falco's priorities beside our own levels, for the colour and the order. Its own word is shown.
_LEVELS: dict[str, Severity] = {
    "emergency": "critical",
    "alert": "critical",
    "critical": "critical",
    "error": "high",
    "warning": "medium",
    "notice": "low",
}
_SHOWN = ("container", "image", "process", "user", "node", "tags")


class Event(BaseModel):
    at: UtcDatetime
    text: str


class RuntimeAlert(BaseModel):
    id: str
    source: str
    title: str  # Falco's rule
    level: Severity
    priority: str
    namespace: str | None  # None: about a node
    pod: str | None
    workload: Target | None  # what the pod belongs to, or the pod itself
    facts: dict[str, str]
    events: list[Event]  # what Falco said: the first, then the newest different ones
    count: int
    first_seen: UtcDatetime
    last_seen: UtcDatetime
    # What the model made of it. None: it was not asked.
    triage: Triage | None
    asking: bool = False


class RuntimeOut(BaseModel):
    connected: bool  # a Falco source covers this cluster
    alerts: list[RuntimeAlert] = Field(default_factory=list)


def _workload(alert: IntakeAlert, workloads: Iterable[Target]) -> Target | None:
    if not alert.namespace or not alert.target:
        return None
    named = Target(kind=alert.target_kind or "Pod", name=alert.target, namespace=alert.namespace)
    if (target := intake.target_of(alert)) is None or named.kind != "Pod":
        return named
    owners = [w for w in workloads if about(target, f"{w.kind}/{w.namespace}/{w.name}")]
    return max(owners, key=lambda w: len(w.name), default=named)


def view(alert: IntakeAlert, source: AlertSource, workloads: Iterable[Target]) -> RuntimeAlert:
    out: AlertOut = intake.alert_view(alert, source)
    priority = out.severity or "notice"
    said: list[dict[str, Any]] = alert.events or []
    return RuntimeAlert(
        id=out.id,
        source=out.source,
        title=out.title,
        level=_LEVELS.get(priority, "low"),
        priority=priority,
        namespace=out.namespace,
        pod=alert.labels.get("pod"),
        workload=_workload(alert, workloads),
        facts={name: alert.labels[name] for name in _SHOWN if name in alert.labels},
        events=[Event(at=datetime.fromisoformat(e["at"]), text=e["text"]) for e in said],
        count=out.count,
        first_seen=out.first_seen,
        last_seen=out.last_seen,
        triage=Triage.model_validate(alert.triage) if alert.triage else None,
        asking=alert.triage_state == "running",
    )
