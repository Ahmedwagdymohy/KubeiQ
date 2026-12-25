"""Alert sources, their secrets, and the alerts they delivered: everything in the database.

Taking a delivery is one short transaction: the alerts are stored and answered, and
``intake/engine.py`` does the rest in the background."""

import hashlib
import hmac
import re
import secrets
import string
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import ColumnElement, case, delete, func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from kubeiq.auth.deps import LoginThrottle
from kubeiq.auth.repository import record
from kubeiq.db.models import DEFAULT_ORG, AlertSource, IntakeAlert
from kubeiq.intake.models import (
    AlertOut,
    Brief,
    Incoming,
    Mapping,
    SourceAlertOut,
    SourceIn,
    SourceOut,
    SourceScope,
    Target,
)
from kubeiq.settings.crypto import encrypt

PREFIX = "kiqalr_"  # recognisable in logs and by secret scanners; masked by security/redaction
MAX_SOURCES = 20
KEEP = timedelta(days=14)
KEEP_PER_SOURCE = 500
_CHUNK = 400
STALE = timedelta(days=2)  # older PagerDuty events are copies, not retries
LOOK_AGAIN = timedelta(hours=1)  # a firing alert whose scan found nothing is looked at again
KEEP_EVENTS = 5  # different texts of one runtime alert
LOUD = {"emergency", "alert", "critical"}  # Falco's priorities that may be posted
_LENGTH = 43  # base62: 256 bits, so SHA-256 is enough
_ALPHABET = string.ascii_letters + string.digits
_ID = re.compile(r"[0-9a-f-]{36}")
_NOBODY = hashlib.sha256(secrets.token_bytes(32)).hexdigest()

# Per source and process. Counted after the secret is checked, so someone without it cannot use
# up a source's allowance.
deliveries = LoginThrottle(limit=60, window=60)
# falcosidekick sends every event by itself, and does not try again.
events = LoginThrottle(limit=600, window=60)
_refusal_audit = LoginThrottle(limit=1, window=3600)
_refusal_note = LoginThrottle(limit=1, window=60)


# --- Locks -----------------------------------------------------------------------------------
# Deliveries, the engine and people's edits change the same alerts at the same moment. On Postgres
# two of them would wait for each other for ever if they locked those rows in different orders, so
# everyone locks the source first, if at all, and then alerts by id. SQLite has one writer.


async def lock_source(session: AsyncSession, source_id: str) -> None:
    await session.execute(
        select(AlertSource.id).where(AlertSource.id == source_id).with_for_update()
    )


async def lock_alerts(session: AsyncSession, *where: ColumnElement[bool]) -> None:
    """Before one statement that changes several alerts. One that changes them one by one only
    has to go by id."""
    await session.execute(
        select(IntakeAlert.id).where(*where).order_by(IntakeAlert.id).with_for_update()
    )


# --- Sources ---------------------------------------------------------------------------------


def _hash(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8", "replace")).hexdigest()


def _new_secret(row: AlertSource) -> str:
    value = PREFIX + "".join(secrets.choice(_ALPHABET) for _ in range(_LENGTH))
    row.secret_hash, row.hint = _hash(value), value[-4:]
    return value


def _apply(row: AlertSource, body: SourceIn) -> None:
    row.name, row.enabled, row.use_model = body.name, body.enabled, body.use_model
    row.scopes = [s.model_dump() for s in body.scopes]
    row.mapping = body.mapping.model_dump()
    if body.signing_secret is not None:
        value = body.signing_secret.strip()
        row.signing_secret = encrypt(value) if value else None


async def list_sources(session: AsyncSession) -> list[AlertSource]:
    query = (
        select(AlertSource)
        .where(AlertSource.org_id == DEFAULT_ORG)
        .order_by(AlertSource.created_at, AlertSource.id)
    )
    return list((await session.scalars(query)).all())


async def create(session: AsyncSession, body: SourceIn, username: str) -> tuple[AlertSource, str]:
    """(the source, its secret). The secret cannot be read again."""
    row = AlertSource(kind=body.kind, created_by=username)
    _apply(row, body)
    value = _new_secret(row)
    session.add(row)
    await session.commit()
    return row, value


async def save(session: AsyncSession, row: AlertSource, body: SourceIn) -> None:
    await lock_source(session, row.id)
    _apply(row, body)
    # Alerts that did not match may match now.
    lost = (
        IntakeAlert.source_id == row.id,
        IntakeAlert.state == "unmatched",
        IntakeAlert.status == "firing",
    )
    await lock_alerts(session, *lost)
    await session.execute(update(IntakeAlert).where(*lost).values(state="received", reason=None))
    await session.commit()


async def new_secret(session: AsyncSession, row: AlertSource) -> str:
    """The old secret stops working at once."""
    value = _new_secret(row)
    await session.commit()
    return value


async def remove(session: AsyncSession, row: AlertSource) -> None:
    await lock_source(session, row.id)
    await lock_alerts(session, IntakeAlert.source_id == row.id)
    # SQLite does not enforce the cascade.
    await session.execute(delete(IntakeAlert).where(IntakeAlert.source_id == row.id))
    await session.delete(row)
    await session.commit()


async def find(session: AsyncSession, source_id: str) -> AlertSource | None:
    """By the id in the address, which anyone may type."""
    return await session.get(AlertSource, source_id) if _ID.fullmatch(source_id) else None


async def authenticate(session: AsyncSession, source_id: str, value: str) -> AlertSource | None:
    """The source when the secret is its own. An unknown source takes the same path."""
    row = await find(session, source_id)
    right = hmac.compare_digest(row.secret_hash if row else _NOBODY, _hash(value))
    return row if row is not None and right else None


async def refused(session: AsyncSession, row: AlertSource, code: str, reason: str) -> None:
    """Note a refused delivery without a flood: on the source at most once a minute, in the
    activity log once an hour per source and reason. ``reason`` is ours, never the caller's."""
    if _refusal_note.allow(f"{row.id}:{code}"):
        await session.execute(
            update(AlertSource)
            .where(AlertSource.id == row.id)
            .values(last_refused_at=datetime.now(UTC), last_refusal=reason[:255])
        )
        await session.commit()
    if _refusal_audit.allow(f"{row.id}:{code}"):
        await record(
            session, "alert source", "alerts.refused", target=row.name, detail=reason, ok=False
        )


async def counts(session: AsyncSession) -> dict[str, tuple[int, int]]:
    """Per source: (firing, unmatched)."""
    rows = await session.execute(
        select(
            IntakeAlert.source_id,
            func.count(),
            func.sum(case((IntakeAlert.state == "unmatched", 1), else_=0)),
        )
        .where(IntakeAlert.org_id == DEFAULT_ORG, IntakeAlert.status == "firing")
        .group_by(IntakeAlert.source_id)
    )
    return {source_id: (int(firing), int(lost or 0)) for source_id, firing, lost in rows.all()}


def view(row: AlertSource, count: tuple[int, int] = (0, 0)) -> SourceOut:
    return SourceOut.model_validate(
        {
            "id": row.id,
            "name": row.name,
            "kind": row.kind,
            "enabled": row.enabled,
            "scopes": row.scopes,
            "mapping": row.mapping,
            "use_model": row.use_model,
            "signed": bool(row.signing_secret),
            "hint": f"{PREFIX}...{row.hint}",
            "created_by": row.created_by,
            "created_at": row.created_at,
            "last_used_at": row.last_used_at,
            "last_refused_at": row.last_refused_at,
            "last_refusal": row.last_refusal,
            "firing": count[0],
            "unmatched": count[1],
        }
    )


def scopes_of(row: AlertSource) -> list[SourceScope]:
    return [SourceScope.model_validate(s) for s in row.scopes]


def mapping_of(row: AlertSource) -> Mapping:
    return Mapping.model_validate(row.mapping)


# --- Deliveries ------------------------------------------------------------------------------


async def take(session: AsyncSession, source_id: str, items: list[Incoming], now: datetime) -> bool:
    """Store a delivery. True when there is something to look into."""
    items = _latest(items)
    for attempt in (1, 2):
        try:
            return await _take(session, source_id, items, now)
        except IntegrityError:  # the same new alert twice at the same moment, or no source left
            await session.rollback()
            if attempt == 2:
                raise
    return False


def _latest(items: list[Incoming]) -> list[Incoming]:
    """One message per alert, the newest: a delivery may name the same one twice."""
    newest: dict[str, Incoming] = {}
    for item in items:
        if item.key not in newest or item.at >= newest[item.key].at:
            newest[item.key] = item
    return list(newest.values())


async def _take(
    session: AsyncSession, source_id: str, items: list[Incoming], now: datetime
) -> bool:
    # Written first on purpose: it locks this source, so two copies of a delivery at once are
    # taken one after the other.
    await session.execute(
        update(AlertSource).where(AlertSource.id == source_id).values(last_used_at=now)
    )
    found = await session.scalars(
        select(IntakeAlert)
        .where(IntakeAlert.source_id == source_id, IntakeAlert.key.in_([i.key for i in items]))
        .execution_options(populate_existing=True)
    )
    known = {row.key: row for row in found.all()}
    fresh = False
    for item in items:
        row = known.get(item.key)
        if row is not None and item.runtime:
            fresh |= _another(row, item, now)
        elif row is not None:
            fresh |= _again(row, item, now)
        elif item.status == "firing":
            session.add(_first(source_id, item, now))
            fresh = True
        # Resolved and never seen firing: nothing to say about it.
    await session.flush()
    await _prune(session, source_id, now)
    await session.commit()
    return fresh


def _first(source_id: str, item: Incoming, now: datetime) -> IntakeAlert:
    return IntakeAlert(
        source_id=source_id,
        key=item.key,
        title=item.title,
        summary=item.summary,
        severity=item.severity,
        labels=item.labels,
        status="firing",
        state="received",
        event_at=item.at,
        first_seen=now,
        last_seen=now,
        count=1,
        runtime=item.runtime,
        events=[_event(item, now)] if item.runtime else [],
    )


def _event(item: Incoming, now: datetime) -> dict[str, Any]:
    return {"at": now.isoformat(timespec="seconds"), "text": item.summary or ""}


def _another(row: IntakeAlert, item: Incoming, now: datetime) -> bool:
    """The same runtime alert again. Its first words stay and different ones are kept beside them:
    what matters may be in the first event or in the last. True when it needs a look."""
    row.last_seen, row.event_at = now, now
    row.count += 1
    said = list(row.events or [])
    if all(e["text"] != (item.summary or "") for e in said):
        row.events = [*said[:1], *said[1:][-(KEEP_EVENTS - 2) :], _event(item, now)]
    row.summary, row.labels = item.summary, item.labels
    if row.state == "unmatched":  # the pod may have a namespace label now, or the mapping changed
        row.state, row.reason = "received", None
    return row.state == "received" or item.severity in LOUD


def _again(row: IntakeAlert, item: Incoming, now: datetime) -> bool:
    """The same alert again: a repeat, its end, or its return. True when it needs a look."""
    if item.at < row.event_at:
        return False  # an old message that was retried or replayed: the newer one stands
    row.last_seen = now
    row.count += 1
    if item.status == "resolved":
        if row.status != "resolved":
            row.status, row.resolved_at, row.event_at = "resolved", now, item.at
            if row.state in ("received", "waiting"):
                row.state, row.reason = "skipped", "Resolved before KubeiQ looked"
        return False
    returned = row.status == "resolved"
    if returned and item.at == row.event_at:
        return False
    row.title, row.summary, row.severity = item.title, item.summary, item.severity
    row.labels, row.event_at, row.status = item.labels, item.at, "firing"
    if returned:
        row.first_seen, row.resolved_at = now, None
    looked = row.investigated_at
    if (
        returned
        or row.state in ("unmatched", "skipped", "failed")
        or (row.state == "clear" and (looked is None or now - looked >= LOOK_AGAIN))
    ):
        row.state, row.reason = "received", None
        return True
    return row.state == "received"


async def _prune(session: AsyncSession, source_id: str, now: datetime) -> None:
    kept = (
        select(IntakeAlert.id)
        .where(IntakeAlert.source_id == source_id)
        .order_by(IntakeAlert.last_seen.desc(), IntakeAlert.id)
        .limit(KEEP_PER_SOURCE)
        .subquery()
    )
    # An alert the engine is busy with stays until the next delivery: this one already holds
    # others, so it must not wait here.
    old = await session.scalars(
        select(IntakeAlert.id)
        .where(
            IntakeAlert.source_id == source_id,
            (IntakeAlert.last_seen < now - KEEP) | IntakeAlert.id.not_in(select(kept.c.id)),
        )
        .with_for_update(skip_locked=True)
    )
    ids = list(old.all())
    for start in range(0, len(ids), _CHUNK):
        await session.execute(
            delete(IntakeAlert)
            .where(IntakeAlert.id.in_(ids[start : start + _CHUNK]))
            .execution_options(synchronize_session=False)
        )


# --- Reading ---------------------------------------------------------------------------------


async def recent(
    session: AsyncSession,
    *,
    source_id: str | None = None,
    clusters: set[str] | None = None,
    investigation_id: str | None = None,
    since: datetime | None = None,
    runtime: bool | None = None,
    limit: int = 200,
) -> list[tuple[IntakeAlert, AlertSource]]:
    query = (
        select(IntakeAlert, AlertSource)
        .join(AlertSource, AlertSource.id == IntakeAlert.source_id)
        .where(IntakeAlert.org_id == DEFAULT_ORG)
    )
    if source_id:
        query = query.where(IntakeAlert.source_id == source_id)
    if clusters is not None:
        query = query.where(IntakeAlert.cluster_id.in_(clusters))
    if investigation_id:
        query = query.where(IntakeAlert.investigation_id == investigation_id)
    if since:
        query = query.where(IntakeAlert.last_seen >= since)
    if runtime is not None:
        query = query.where(IntakeAlert.runtime.is_(runtime))
    query = query.order_by(IntakeAlert.last_seen.desc(), IntakeAlert.id).limit(limit)
    return [(alert, source) for alert, source in (await session.execute(query)).all()]


def _facts(alert: IntakeAlert, source: AlertSource) -> dict[str, Any]:
    names = AlertOut.model_fields.keys() - {"source", "kind"}
    return {name: getattr(alert, name) for name in names} | {
        "source": source.name,
        "kind": source.kind,
    }


def alert_view(alert: IntakeAlert, source: AlertSource) -> AlertOut:
    return AlertOut.model_validate(_facts(alert, source))


def source_alert_view(alert: IntakeAlert, source: AlertSource) -> SourceAlertOut:
    return SourceAlertOut.model_validate(_facts(alert, source) | {"labels": alert.labels})


def target_of(alert: IntakeAlert) -> Target | None:
    if not alert.cluster_id or not alert.namespace:
        return None
    return Target(
        cluster_id=alert.cluster_id,
        namespace=alert.namespace,
        kind=alert.target_kind,
        name=alert.target,
    )


async def brief(session: AsyncSession, investigation_id: str, origin: str) -> Brief:
    """What the investigation is told about the alerts it was started for."""
    source = await session.get(AlertSource, origin.partition(":")[2])
    rows = await session.scalars(
        select(IntakeAlert)
        .where(IntakeAlert.investigation_id == investigation_id)
        .order_by(IntakeAlert.first_seen)
        .limit(100)
    )
    alerts = list(rows.all())
    targets = [t for a in alerts if (t := target_of(a))]
    if any(t.name is None for t in targets):
        targets = []  # one of them is about the namespace as a whole
    return Brief(
        use_model=bool(source and source.use_model),
        targets=targets,
        alerts=[_for_model(a) for a in alerts[:5]],
    )


def _for_model(alert: IntakeAlert) -> dict[str, str]:
    said = {
        "name": alert.title,
        "severity": alert.severity,
        "text": (alert.summary or "")[:300],
        "about": alert.target,
        "first_received": alert.first_seen.isoformat(timespec="seconds"),
    }
    return {key: value for key, value in said.items() if value}


async def posted_since(session: AsyncSession, since: datetime) -> dict[str, datetime]:
    """Alert key -> when Alert Intake last posted a diagnosis for it."""
    rows = await session.execute(
        select(IntakeAlert.posted_key, func.max(IntakeAlert.posted_at))
        .where(IntakeAlert.org_id == DEFAULT_ORG, IntakeAlert.posted_at >= since)
        .group_by(IntakeAlert.posted_key)
    )
    return {key: at for key, at in rows.all() if key and at}


async def posted_titles(session: AsyncSession, since: datetime) -> list[str]:
    rows = await session.scalars(
        select(IntakeAlert.posted_title).where(
            IntakeAlert.org_id == DEFAULT_ORG, IntakeAlert.posted_at >= since
        )
    )
    return [title for title in rows.all() if title]
