"""What each sender posts, turned into ``Incoming``. Everything here is hostile until cleaned:
texts are cut before they are redacted (the patterns are slow on long input), addresses in the
payload are never read, and an unexpected shape is refused as a whole."""

import base64
import binascii
import hashlib
import hmac
import json
import re
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

from pydantic import BaseModel, Field, ValidationError

from kubeiq.intake.match import pod_stem
from kubeiq.intake.models import Incoming, SenderKind
from kubeiq.security.redaction import redact_command, redact_env_value
from kubeiq.security.text import clean

MAX_ALERTS = 100  # per delivery; the rest is left out and the source's page says so
MAX_LABELS = 40
TITLE, SUMMARY, LABEL_NAME, LABEL_VALUE = 200, 600, 64, 256
_SEVERITY = re.compile(r"^[A-Za-z0-9 _-]{1,24}$")
# "namespace=shop", "namespace: shop" in a title or description.
_PAIR = re.compile(
    r"(?<![A-Za-z0-9_.-])([A-Za-z_][A-Za-z0-9_.-]{0,62})\s?[=:]\s?\"?([A-Za-z0-9][A-Za-z0-9._-]{0,252})"
)


class PayloadError(ValueError):
    """The body is not what this sender posts. The message is safe to return."""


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
        if _from_falco(alert):
            if event := _through_alertmanager(alert, now):
                items.append(event)
            continue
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


class _Falco(BaseModel):
    rule: str = Field(min_length=1)
    priority: str
    output: str = ""
    source: str | None = None
    hostname: str | None = None
    tags: list[str] | None = None
    output_fields: dict[str, Any] | None = None


# Falco's priorities that are worth keeping. Informational and Debug say what goes on, not what is
# wrong, and falcosidekick's own test message is one of them.
_PRIORITIES = {"emergency", "alert", "critical", "error", "warning", "notice"}
# Our label -> the names Falco has for it: system calls first, then the Kubernetes audit log.
_FALCO_FIELDS = {
    "cluster": ("cluster", "cluster_name", "k8s.cluster.name"),
    "namespace": ("k8s.ns.name", "ka.target.namespace"),
    "deployment": ("k8s.deployment.name",),
    "pod": ("k8s.pod.name", "ka.target.pod.name"),
    "container": ("container.name", "container.id"),
    "image": ("container.image.repository",),
    "process": ("proc.name",),
    "user": ("user.name", "ka.user.name"),
}
_PLAIN_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_-]{0,62}$")


def _runtime(
    rule: str,
    priority: str,
    output: str,
    fields: dict[str, Any],
    node: str | None,
    tags: list[str],
    now: datetime,
) -> Incoming | None:
    """One Falco event. Its output repeats command lines and file names, which whoever got into a
    container can choose: data to show, never something to act on."""
    level = priority.strip().lower()
    if level not in _PRIORITIES:
        return None
    given = {
        str(k): str(v).strip()
        for k, v in list(fields.items())[:200]
        if isinstance(v, str | int) and str(v).strip() not in ("", "<NA>", "null", "None")
    }
    labels = {"rule": rule}
    for name, sources in _FALCO_FIELDS.items():
        if value := next((given[s] for s in sources if s in given), None):
            labels[name] = value
    if node:
        labels["node"] = node
    if tags:
        labels["tags"] = ", ".join(tags[:20])
    # What an admin added to every event in falcosidekick ("customfields"), for the mapping.
    for name in [k for k in given if _PLAIN_NAME.fullmatch(k)][:10]:
        labels.setdefault(name, given[name])
    labels = _labels(labels)
    where = pod_stem(labels["pod"]) if "pod" in labels else labels.get("node", "")
    parts = (labels.get(k, "") for k in ("cluster", "namespace", "container"))
    return Incoming(
        # Not by the output: it names a process id, so every repeat would be another alert.
        key=_key("falco", rule, where, *parts),
        status="firing",
        title=clean(rule, TITLE),
        summary=clean(redact_command(output[: SUMMARY * 2]), SUMMARY) or None,
        severity=level,
        labels=labels,
        # Several nodes report at once and out of order. The time KubeiQ got it is good enough.
        at=now,
        runtime=True,
    )


def _falco(body: Any, now: datetime) -> tuple[list[Incoming], int]:
    """falcosidekick's webhook, which is also what Falco itself posts: one event at a time."""
    event = _Falco.model_validate(body)
    item = _runtime(
        event.rule,
        event.priority,
        event.output,
        event.output_fields or {},
        event.hostname,
        event.tags or [],
        now,
    )
    return ([item] if item else []), 0


def _from_falco(alert: _Alert) -> bool:
    """falcosidekick can also send to Alertmanager, which passes it on here."""
    return alert.labels.get("source") == "falco" and {"rule", "priority"} <= alert.labels.keys()


def _through_alertmanager(alert: _Alert, now: datetime) -> Incoming | None:
    if alert.status == "resolved":
        return None  # it only means that no other one came
    labels, notes = dict(alert.labels), alert.annotations
    rule, priority = labels.pop("rule"), labels.pop("priority")
    fields: dict[str, Any] = {"cluster": labels.get("cluster", "")}
    for names in _FALCO_FIELDS.values():
        for name in names:  # Alertmanager's label names have no dots
            if value := labels.get(name.replace(".", "_")):
                fields[name] = value
    output = notes.get("description") or notes.get("info") or notes.get("summary") or ""
    return _runtime(rule, priority, output, fields, labels.get("hostname"), [], now)


# --- Where Opsgenie's users went ---------------------------------------------------------------
# Written from each vendor's published webhook format. Every field but the id is optional here on
# purpose: a field that is missing or of another shape costs a label, not the alert.


def _text(value: Any) -> str:
    return str(value) if isinstance(value, str | int) and not isinstance(value, bool) else ""


def _named(value: Any) -> str:
    """A name out of "sev1", {"name": "sev1"} or {"slug": "sev1"}."""
    if isinstance(value, dict):
        return _text(value.get("name")) or _text(value.get("slug"))
    return _text(value)


def _first_named(value: Any) -> str:
    items = value if isinstance(value, list) else []
    return next((name for item in items[:20] if (name := _named(item))), "")


class _Grafana(BaseModel):
    alerts: list[_Alert]


def _grafana(body: Any, now: datetime) -> tuple[list[Incoming], int]:
    """Grafana Alerting's webhook contact point: Alertmanager's alerts in another envelope."""
    payload = _Grafana.model_validate(body)
    items = []
    for alert in payload.alerts[:MAX_ALERTS]:
        labels, notes = alert.labels, alert.annotations
        identity = alert.fingerprint or json.dumps(labels, sort_keys=True)
        items.append(
            Incoming(
                key=_key("grafana", identity),
                status=alert.status,
                title=clean(labels.get("alertname") or "Alert without a name", TITLE),
                summary=clean(
                    notes.get("summary") or notes.get("description") or "", SUMMARY, lines=True
                )
                or None,
                severity=_severity(labels.get("severity")),
                labels=_labels(labels),
                at=_time(alert.startsAt if alert.status == "firing" else alert.endsAt, now),
            )
        )
    return items, max(0, len(payload.alerts) - MAX_ALERTS)


class _IncidentIo(BaseModel):
    event_type: str = Field(min_length=1, max_length=120)


# incident_status.category
_IO_OPEN = {"triage", "live"}
_IO_OVER = {"closed", "declined", "merged", "canceled", "learning"}


def _io_value(value: Any) -> str:
    if not isinstance(value, dict):
        return ""
    option, entry = value.get("value_option"), value.get("value_catalog_entry")
    return (
        _text(value.get("value_text"))
        or _text(value.get("literal"))
        or _text(value.get("label"))
        or (_text(option.get("value")) if isinstance(option, dict) else "")
        or _named(entry)
        or _named(value.get("catalog_entry"))
        or _text(value.get("value_numeric"))
    )


def _io_fields(entries: Any, holder: str, values: str) -> dict[str, str]:
    """Custom fields of an incident, or attributes of an alert: name -> its first value."""
    found: dict[str, str] = {}
    for entry in (entries if isinstance(entries, list) else [])[:MAX_LABELS]:
        if not isinstance(entry, dict):
            continue
        name = _named(entry.get(holder))
        many = entry.get(values)
        first = many[0] if isinstance(many, list) and many else entry.get("value")
        if name and (value := _io_value(first)):
            found[name.strip().lower().replace(" ", "_")] = value
    return found


def _incidentio(body: Any, now: datetime) -> tuple[list[Incoming], int]:
    event = _IncidentIo.model_validate(body).event_type
    data = body.get(event)
    if not isinstance(data, dict):
        return [], 0
    if isinstance(data.get("incident"), dict):  # a status update carries the incident inside
        data = data["incident"]
    ident = _text(data.get("id"))
    if event.startswith("public_alert."):
        state = _text(data.get("status"))
        if not ident or state not in ("firing", "resolved"):
            return [], 0
        title = clean(_text(data.get("title")), TITLE) or "incident.io alert"
        summary = clean(_text(data.get("description")), SUMMARY, lines=True)
        fields = _io_fields(data.get("attributes"), "attribute", "array_value")
        status: Literal["firing", "resolved"] = "firing" if state == "firing" else "resolved"
        at = data.get("created_at") if status == "firing" else data.get("resolved_at")
        key = _key("incidentio", "alert", _text(data.get("deduplication_key")) or ident)
        severity = fields.get("severity") or fields.get("priority")
    elif event.startswith("public_incident."):
        category = _named_category(data.get("incident_status"))
        if not ident or data.get("mode") in ("tutorial", "retrospective"):
            return [], 0
        if category not in _IO_OPEN | _IO_OVER:
            return [], 0  # paused, or a status this version does not know
        title = clean(_text(data.get("name")), TITLE) or "incident.io incident"
        summary = clean(_text(data.get("summary")), SUMMARY, lines=True)
        fields = _io_fields(data.get("custom_field_entries"), "custom_field", "values")
        status = "firing" if category in _IO_OPEN else "resolved"
        at = data.get("created_at") if status == "firing" else data.get("updated_at")
        key = _key("incidentio", "incident", ident)
        severity = _named(data.get("severity"))
    else:
        return [], 0  # private ones carry an id and nothing to read; the rest is not about alerts
    item = Incoming(
        key=key,
        status=status,
        title=title,
        summary=summary or None,
        severity=_severity(severity),
        labels=_with_pairs(_labels(fields), title, summary),
        at=_time(at if isinstance(at, str) else None, now),
    )
    return [item], 0


def _named_category(value: Any) -> str:
    return _text(value.get("category")) if isinstance(value, dict) else ""


class _RootlyEvent(BaseModel):
    type: str = Field(min_length=1, max_length=120)
    issued_at: str | None = None


class _Rootly(BaseModel):
    event: _RootlyEvent
    data: dict[str, Any]


_ROOTLY_OVER = {"resolved", "mitigated", "cancelled", "canceled", "closed", "completed"}


def _rootly(body: Any, now: datetime) -> tuple[list[Incoming], int]:
    payload = _Rootly.model_validate(body)
    what, _, action = payload.event.type.partition(".")
    data = payload.data
    ident = _text(data.get("id"))
    if what not in ("incident", "alert") or not ident:
        return [], 0  # post-mortems, action items, pulses: not something to look into
    if data.get("kind") in ("test", "test_sub", "example", "example_sub"):
        return [], 0  # Rootly's own practice incidents
    over = (
        action in _ROOTLY_OVER | {"deleted"}
        or _text(data.get("status")).lower() in _ROOTLY_OVER
        or any(data.get(k) for k in ("resolved_at", "cancelled_at", "ended_at"))
    )
    summary = clean(_text(data.get("summary")), SUMMARY, lines=True)
    title = clean(_text(data.get("title")), TITLE) or clean(summary, TITLE) or f"Rootly {what}"
    raw = data.get("labels")
    labels = {str(k): _text(v) for k, v in raw.items()} if isinstance(raw, dict) else {}
    for name, key in (("service", "services"), ("environment", "environments")):
        if value := _first_named(data.get(key)):
            labels.setdefault(name, value)
    at = data.get("started_at") or data.get("created_at")
    if over:
        at = data.get("resolved_at") or data.get("ended_at") or payload.event.issued_at
    item = Incoming(
        key=_key("rootly", what, ident),
        status="resolved" if over else "firing",
        title=title,
        summary=summary or None,
        severity=_severity(_named(data.get("severity"))),
        labels=_with_pairs(_labels(labels), title, summary),
        at=_time(at if isinstance(at, str) else None, now),
    )
    return [item], 0


class _BetterStackData(BaseModel):
    id: str | int
    attributes: dict[str, Any] = Field(default_factory=dict)


class _BetterStack(BaseModel):
    data: _BetterStackData
    event: str | None = None


def _betterstack(body: Any, now: datetime) -> tuple[list[Incoming], int]:
    """Better Stack's incident webhook with its default body."""
    payload = _BetterStack.model_validate(body)
    event = (payload.event or "").lower()
    if "comment" in event:
        return [], 0
    facts = payload.data.attributes
    over = (
        bool(facts.get("resolved_at"))
        or "resolved" in event
        or _text(facts.get("status")).lower() == "resolved"
    )
    title = clean(_text(facts.get("name")), TITLE) or "Better Stack incident"
    cause = clean(_text(facts.get("cause")), SUMMARY, lines=True)
    labels = {"monitor": title}  # for a rule: Better Stack watches addresses, not workloads
    extra = facts.get("metadata")
    for entry in (extra if isinstance(extra, list) else [])[:MAX_LABELS]:
        if isinstance(entry, dict) and (name := _text(entry.get("key"))):
            values = entry.get("values")
            first = values[0] if isinstance(values, list) and values else None
            value = _text(first.get("value")) if isinstance(first, dict) else _text(first)
            if value:
                labels.setdefault(name, value)
    at = facts.get("resolved_at") if over else facts.get("started_at")
    item = Incoming(
        key=_key("betterstack", str(payload.data.id)),
        status="resolved" if over else "firing",
        title=title,
        summary=cause or None,
        labels=_with_pairs(_labels(labels), title, cause),
        at=_time(at if isinstance(at, str) else None, now),
    )
    return [item], 0


_PARSERS = {
    "alertmanager": _alertmanager,
    "pagerduty": _pagerduty,
    "opsgenie": _opsgenie,
    "falco": _falco,
    "grafana": _grafana,
    "incidentio": _incidentio,
    "rootly": _rootly,
    # Jira Service Management took over Opsgenie's webhook integration with its format.
    "jsm": _opsgenie,
    "betterstack": _betterstack,
}
_NAMES = {
    "alertmanager": "an Alertmanager",
    "pagerduty": "a PagerDuty V3",
    "opsgenie": "an Opsgenie",
    "falco": "a falcosidekick",
    "grafana": "a Grafana Alerting",
    "incidentio": "an incident.io",
    "rootly": "a Rootly",
    "jsm": "a Jira Service Management",
    "betterstack": "a Better Stack incident",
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
        # A key of the body is the sender's text: only what a field name is made of is kept.
        where = ".".join(str(part) for part in exc.errors()[0]["loc"][:4])[:80]
        where = re.sub(r"[^A-Za-z0-9_.\[\]-]", "?", where)
        raise PayloadError(
            f"This is not {_NAMES[kind]} webhook" + (f" (check {where})" if where else "")
        ) from exc


def signature_ok(secret: str, raw: bytes, header: str | None) -> bool:
    """PagerDuty V3: ``X-PagerDuty-Signature: v1=<hex HMAC-SHA256 of the body>``, several of
    them separated by commas while a secret is being replaced."""
    expected = b"v1=" + hmac.new(secret.encode(), raw, hashlib.sha256).hexdigest().encode()
    given = [part.strip().encode("utf-8", "replace") for part in (header or "").split(",")[:10]]
    return any([hmac.compare_digest(expected, part) for part in given])


SIGNED_WITHIN = timedelta(minutes=5)  # a signed time older or newer than this is a copy
# The header each tool puts its signature in: a delivery without it is not worth a look.
SIGNATURE_HEADER = {
    "pagerduty": "x-pagerduty-signature",
    "grafana": "x-grafana-alerting-signature",
    "incidentio": "webhook-signature",
    "rootly": "x-rootly-signature",
}


def _recent(stamp: str, now: datetime) -> bool:
    if not stamp.isascii() or not stamp.isdigit() or len(stamp) > 12:
        return False
    try:
        when = datetime.fromtimestamp(int(stamp), UTC)
    except (ValueError, OverflowError, OSError):
        return False
    return abs(now - when) <= SIGNED_WITHIN


def _same(expected: bytes, given: str) -> bool:
    return hmac.compare_digest(expected, given.strip().encode("utf-8", "replace"))


def _grafana_signed(secret: str, raw: bytes, headers: Mapping[str, str]) -> bool:
    """Hex HMAC-SHA256 of the body. With Grafana's optional timestamp header the signed text is
    another one, and KubeiQ would not know the header's name: the guide says to leave it off."""
    expected = hmac.new(secret.encode(), raw, hashlib.sha256).hexdigest().encode()
    return _same(expected, headers.get("x-grafana-alerting-signature", ""))


MIN_SIGNING_KEY = 16  # bytes, or characters where the tool's secret is plain text


def signing_secret_problem(kind: str, secret: str) -> str | None:
    """Why this signing secret cannot be saved, in words for the form. None when it can."""
    secret = secret.strip()
    if kind == "incidentio":
        try:
            key = base64.b64decode(secret.removeprefix("whsec_"), validate=True)
        except (binascii.Error, ValueError):
            return "This is not an incident.io signing secret. It starts with whsec_"
        if len(key) < MIN_SIGNING_KEY:
            return "The signing secret is incomplete. Copy all of it, starting with whsec_"
    elif len(secret) < MIN_SIGNING_KEY:
        return f"A signing secret has at least {MIN_SIGNING_KEY} characters. Copy all of it"
    return None


def _rootly_signed(secret: str, raw: bytes, headers: Mapping[str, str], now: datetime) -> bool:
    """``X-Rootly-Signature: t=<unix time>,v1=<hex HMAC-SHA256 of the time and the body>``."""
    parts = dict(
        part.strip().partition("=")[::2]
        for part in headers.get("x-rootly-signature", "").split(",")[:6]
    )
    stamp, given = parts.get("t", ""), parts.get("v1", "")
    if not given or not _recent(stamp, now):
        return False
    expected = hmac.new(secret.encode(), stamp.encode() + raw, hashlib.sha256).hexdigest()
    return _same(expected.encode(), given)


def _standard_signed(secret: str, raw: bytes, headers: Mapping[str, str], now: datetime) -> bool:
    """Standard Webhooks, which incident.io sends through Svix: ``webhook-signature`` holds
    ``v1,<base64 HMAC-SHA256 of "<id>.<time>.<body>">``, several of them separated by spaces,
    and the secret is base64 after ``whsec_``."""
    ident, stamp = headers.get("webhook-id", ""), headers.get("webhook-timestamp", "")
    if not ident or len(ident) > 256 or not _recent(stamp, now):
        return False
    try:
        key = base64.b64decode(secret.strip().removeprefix("whsec_"), validate=True)
    except (binascii.Error, ValueError):
        return False
    if len(key) < MIN_SIGNING_KEY:
        return False  # "whsec_" alone is an empty key, which anyone can sign with
    signed = ident.encode("utf-8", "replace") + b"." + stamp.encode() + b"." + raw
    expected = base64.b64encode(hmac.new(key, signed, hashlib.sha256).digest())
    given = [
        part.partition(",")[2] for part in headers.get("webhook-signature", "").split(" ")[:10]
    ]
    return any([_same(expected, part) for part in given if part])


def signed(kind: str, secret: str, raw: bytes, headers: Mapping[str, str], now: datetime) -> bool:
    """Did the tool that knows ``secret`` send exactly this body, and just now where the tool
    signs the time too? ``headers`` has lower-case names."""
    if kind == "pagerduty":
        return signature_ok(secret, raw, headers.get("x-pagerduty-signature"))
    if kind == "grafana":
        return _grafana_signed(secret, raw, headers)
    if kind == "rootly":
        return _rootly_signed(secret, raw, headers, now)
    if kind == "incidentio":
        return _standard_signed(secret, raw, headers, now)
    return False
