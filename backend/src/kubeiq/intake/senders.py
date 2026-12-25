"""What each sender posts, turned into ``Incoming``. Everything here is hostile until cleaned:
texts are cut before they are redacted (the patterns are slow on long input), addresses in the
payload are never read, and an unexpected shape is refused as a whole."""

import hashlib
import hmac
import json
import re
from datetime import UTC, datetime
from typing import Any, Literal

from pydantic import BaseModel, Field, ValidationError

from kubeiq.intake.models import Incoming, SenderKind
from kubeiq.security.redaction import redact, redact_env_value

MAX_ALERTS = 100  # per delivery; the rest is left out and the source's page says so
MAX_LABELS = 40
TITLE, SUMMARY, LABEL_NAME, LABEL_VALUE = 200, 600, 64, 256
_SLACK = 200  # redacted with some text after the cut, so a secret cut in half is still seen
_SEVERITY = re.compile(r"^[A-Za-z0-9 _-]{1,24}$")
# "namespace=shop", "namespace: shop" in a title or description.
_PAIR = re.compile(
    r"(?<![A-Za-z0-9_.-])([A-Za-z_][A-Za-z0-9_.-]{0,62})\s?[=:]\s?\"?([A-Za-z0-9][A-Za-z0-9._-]{0,252})"
)


class PayloadError(ValueError):
    """The body is not what this sender posts. The message is safe to return."""


def clean(value: object, limit: int, lines: bool = False) -> str:
    """Safe to store, show and compare: no control or direction-changing characters, no lone
    surrogates (Postgres refuses both), secrets masked, cut to ``limit``."""
    text = str(value)[: limit + _SLACK].encode("utf-8", "replace").decode()
    text = "".join(c if c.isprintable() or (lines and c == "\n") else " " for c in text)
    text = redact(text) if lines else redact(" ".join(text.split()))
    return text.strip()[:limit].rstrip()


def _labels(raw: dict[str, str]) -> dict[str, str]:
    labels = {}
    for name, value in list(raw.items())[:MAX_LABELS]:
        key = clean(name, LABEL_NAME)
        if key and value:
            labels[key] = redact_env_value(key, clean(value, LABEL_VALUE))
    return labels


def _with_pairs(labels: dict[str, str], *texts: str | None) -> dict[str, str]:
    """PagerDuty and Opsgenie often carry labels only as text. A real label always wins."""
    known = {name.lower() for name in labels}
    for text in texts:
        for name, value in _PAIR.findall(text or ""):
            if len(labels) >= MAX_LABELS:
                return labels
            if name.lower() not in known:
                known.add(name.lower())
                labels[name] = redact_env_value(name, value.rstrip("."))
    return labels


def _severity(value: str | None) -> str | None:
    value = (value or "").strip()
    return value.lower() if _SEVERITY.fullmatch(value) else None


def _key(*parts: str) -> str:
    return hashlib.sha256("\n".join(parts).encode("utf-8", "replace")).hexdigest()


def _time(value: str | int | None, now: datetime) -> datetime:
    """When the sender says it happened. Never in the future, which would make every later
    message about the same alert look old."""
    try:
        if isinstance(value, int):
            # Opsgenie: milliseconds; some of its fields are in nanoseconds.
            seconds = value / (1e9 if value > 10**17 else 1e3)
            when = datetime.fromtimestamp(seconds, UTC)
        else:
            when = datetime.fromisoformat(value or "")
            when = when.astimezone(UTC) if when.tzinfo else when.replace(tzinfo=UTC)
    except (ValueError, OverflowError, OSError):
        return now
    return min(when, now) if when.year >= 2000 else now  # year 1: "not set" in Go


class _Alert(BaseModel):
    status: Literal["firing", "resolved"]
    labels: dict[str, str]
    annotations: dict[str, str] = Field(default_factory=dict)
    startsAt: str | None = None  # noqa: N815 - the sender's names
    endsAt: str | None = None  # noqa: N815
    fingerprint: str | None = None


class _Alertmanager(BaseModel):
    version: Literal["4"]
    alerts: list[_Alert]


def _alertmanager(body: Any, now: datetime) -> tuple[list[Incoming], int]:
    payload = _Alertmanager.model_validate(body)
    items = []
    for alert in payload.alerts[:MAX_ALERTS]:
        labels, notes = alert.labels, alert.annotations
        if labels.get("severity") == "none":
            continue  # Watchdog and InfoInhibitor of kube-prometheus: they fire by design
        identity = alert.fingerprint or json.dumps(labels, sort_keys=True)
        items.append(
            Incoming(
                key=_key("alertmanager", identity),
                status=alert.status,
                title=clean(labels.get("alertname") or "Alert without a name", TITLE),
                summary=clean(
                    notes.get("summary") or notes.get("description") or notes.get("message") or "",
                    SUMMARY,
                    lines=True,
                )
                or None,
                severity=_severity(labels.get("severity")),
                labels=_labels(labels),
                at=_time(alert.startsAt if alert.status == "firing" else alert.endsAt, now),
            )
        )
    return items, max(0, len(payload.alerts) - MAX_ALERTS)


class _Named(BaseModel):
    id: str | None = None
    summary: str | None = None


class _PagerDutyEvent(BaseModel):
    id: str
    event_type: str
    occurred_at: str
    data: dict[str, Any] | None = None


class _PagerDuty(BaseModel):
    event: _PagerDutyEvent


class _Incident(BaseModel):
    id: str
    title: str = ""
    urgency: str | None = None
    priority: _Named | None = None
    service: _Named | None = None


_PAGERDUTY: dict[str, Literal["firing", "resolved"]] = {
    "incident.triggered": "firing",
    "incident.reopened": "firing",
    "incident.resolved": "resolved",
}


def _pagerduty(body: Any, now: datetime) -> tuple[list[Incoming], int]:
    event = _PagerDuty.model_validate(body).event
    status = _PAGERDUTY.get(event.event_type)
    if status is None:
        return [], 0  # acknowledged, reassigned, a ping: nothing to look into
    incident = _Incident.model_validate(event.data or {})
    title = clean(incident.title, TITLE) or "PagerDuty incident"
    labels: dict[str, str] = {}
    if incident.service:
        labels["service"] = incident.service.summary or ""
        labels["service_id"] = incident.service.id or ""
    severity = (incident.priority.summary if incident.priority else None) or incident.urgency
    item = Incoming(
        key=_key("pagerduty", incident.id),
        status=status,
        title=title,
        severity=_severity(severity),
        labels=_with_pairs(_labels(labels), clean(incident.title, SUMMARY)),
        at=_time(event.occurred_at, now),
    )
    return [item], 0


class _OpsgenieAlert(BaseModel):
    alertId: str = Field(min_length=1)  # noqa: N815 - the sender's names
    alias: str | None = None
    message: str = ""
    description: str | None = None
    tags: list[str] = Field(default_factory=list)
    details: dict[str, Any] | None = None
    entity: str | None = None
    priority: str | None = None
    createdAt: int | None = None  # noqa: N815
    updatedAt: int | None = None  # noqa: N815


class _Opsgenie(BaseModel):
    action: str
    alert: _OpsgenieAlert


_OPSGENIE: dict[str, Literal["firing", "resolved"]] = {
    "Create": "firing",
    "Close": "resolved",
    "Delete": "resolved",
}


def _opsgenie(body: Any, now: datetime) -> tuple[list[Incoming], int]:
    payload = _Opsgenie.model_validate(body)
    status = _OPSGENIE.get(payload.action)
    if status is None:
        return [], 0
    alert = payload.alert
    details = {k: str(v) for k, v in (alert.details or {}).items() if isinstance(v, str | int)}
    labels = _labels(details)
    if alert.entity:
        labels.setdefault("entity", clean(alert.entity, LABEL_VALUE))
    description = clean(alert.description or "", SUMMARY, lines=True)
    tags = "\n".join(clean(tag, LABEL_VALUE) for tag in alert.tags[:MAX_LABELS])
    title = clean(alert.message, TITLE) or "Opsgenie alert"
    at = alert.createdAt if status == "firing" else alert.updatedAt
    item = Incoming(
        key=_key("opsgenie", alert.alias or alert.alertId),
        status=status,
        title=title,
        summary=description or None,
        severity=_severity(alert.priority),
        labels=_with_pairs(labels, tags, title, description),
        at=_time(at, now),
    )
    return [item], 0


_PARSERS = {"alertmanager": _alertmanager, "pagerduty": _pagerduty, "opsgenie": _opsgenie}
_NAMES = {
    "alertmanager": "an Alertmanager",
    "pagerduty": "a PagerDuty V3",
    "opsgenie": "an Opsgenie",
}


def parse(kind: SenderKind, raw: bytes, now: datetime) -> tuple[list[Incoming], int]:
    """(the alerts, how many were left out). Raises ``PayloadError``."""
    try:
        body = json.loads(raw)
    except (ValueError, RecursionError) as exc:  # not JSON, not UTF-8, or nested without end
        raise PayloadError("The body is not valid JSON") from exc
    try:
        return _PARSERS[kind](body, now)
    except ValidationError as exc:
        # Which field, never its value: the answer goes back to whoever sent it.
        where = ".".join(str(part) for part in exc.errors()[0]["loc"][:4])[:80]
        raise PayloadError(
            f"This is not {_NAMES[kind]} webhook" + (f" (check {where})" if where else "")
        ) from exc


def signature_ok(secret: str, raw: bytes, header: str | None) -> bool:
    """PagerDuty V3: ``X-PagerDuty-Signature: v1=<hex HMAC-SHA256 of the body>``, several of
    them separated by commas while a secret is being replaced."""
    expected = b"v1=" + hmac.new(secret.encode(), raw, hashlib.sha256).hexdigest().encode()
    given = [part.strip().encode("utf-8", "replace") for part in (header or "").split(",")[:10]]
    return any([hmac.compare_digest(expected, part) for part in given])
