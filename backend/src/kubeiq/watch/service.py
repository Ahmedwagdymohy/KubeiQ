"""Keep incidents in step with what each scan finds."""

from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from kubeiq.agent.diagnosis import Diagnosis, DiagnosisReport
from kubeiq.changes.models import Change, problem
from kubeiq.db.models import DEFAULT_ORG, WatchIncident
from kubeiq.memory.signature import Signature
from kubeiq.settings import repository
from kubeiq.watch.models import WatchSettings

KEY = "watch"
RECURRENCE_WINDOW = timedelta(days=7)
KEEP_RESOLVED = timedelta(days=30)
MAX_PROBLEMS = 20  # remembered per incident
# Without these the scan did not really see the workloads: nothing may be called resolved.
_ESSENTIAL = {"pods", "workloads"}


async def load(session: AsyncSession) -> WatchSettings:
    return WatchSettings(**(await repository.get_value(session, KEY) or {}))


async def save(session: AsyncSession, settings: WatchSettings) -> None:
    await repository.put_value(session, KEY, settings.model_dump())


def _namespace(workload: str) -> str | None:
    parts = workload.split("/")
    return parts[1] if len(parts) == 3 else None


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=UTC)  # SQLite drops the zone


async def open_incidents(
    session: AsyncSession, cluster_id: str | None = None, org_id: str = DEFAULT_ORG
) -> list[WatchIncident]:
    query = select(WatchIncident).where(
        WatchIncident.org_id == org_id, WatchIncident.status == "open"
    )
    if cluster_id:
        query = query.where(WatchIncident.cluster_id == cluster_id)
    return list((await session.scalars(query.order_by(WatchIncident.first_seen))).all())


async def sync(
    session: AsyncSession, report: DiagnosisReport, now: datetime, org_id: str = DEFAULT_ORG
) -> tuple[list[WatchIncident], list[WatchIncident]]:
    """Apply one scan of a whole cluster. Returns (opened, resolved)."""
    cluster_id = report.cluster_id
    known = {i.workload: i for i in await open_incidents(session, cluster_id, org_id)}
    opened: list[WatchIncident] = []
    for diagnosis in report.diagnoses:
        incident = known.pop(diagnosis.workload, None)
        if incident is None:
            incident = WatchIncident(
                org_id=org_id,
                cluster_id=cluster_id,
                namespace=_namespace(diagnosis.workload),
                workload=diagnosis.workload,
                first_seen=now,
                recurrence=1 + await _times_before(session, cluster_id, diagnosis, now, org_id),
            )
            session.add(incident)
            opened.append(incident)
        _update(incident, diagnosis, now)
    blind = _ESSENTIAL & {g.collector for g in report.gaps}
    resolved = [] if blind else list(known.values())
    for incident in resolved:
        incident.status, incident.resolved_at = "resolved", now
    await session.commit()
    return opened, resolved


def _update(incident: WatchIncident, diagnosis: Diagnosis, now: datetime) -> None:
    incident.last_seen = now
    signed = _signed(incident, diagnosis, now)
    incident.severity = diagnosis.severity
    # A model's answer for this incident stays until the problem itself changes.
    kept = (
        incident.source == "ai"
        and diagnosis.source == "rules"
        and (incident.type == _type(diagnosis))
    )
    # What changed before it is looked up once, and stays true while the problem is the same.
    changes = diagnosis.model_dump(mode="json")["changes"]
    if changes is None and problem(incident.title or "") == problem(diagnosis.title):
        changes = (incident.diagnosis or {}).get("changes")
    if kept:
        incident.diagnosis = {**(incident.diagnosis or {}), "changes": changes, **signed}
        return
    incident.type = _type(diagnosis)
    incident.title = diagnosis.title[:512]
    incident.root_cause = diagnosis.root_cause
    incident.command = diagnosis.commands[0] if diagnosis.commands else None
    incident.source = diagnosis.source
    incident.diagnosis = {**diagnosis.model_dump(mode="json"), "changes": changes, **signed}


def _signed(incident: WatchIncident, diagnosis: Diagnosis, now: datetime) -> dict[str, Any]:
    """The signature this incident is remembered by, and since when each problem it went through
    was seen. A later scan that knows less (events and logs expire) does not change it."""
    saved = incident.diagnosis or {}
    known, found = signature_of(incident), diagnosis.signature
    if found is None:
        return {key: saved[key] for key in ("signature", "problems") if key in saved}
    less = (
        known is not None
        and (known.type, known.container) == (found.type, found.container)
        and found.certainty < known.certainty
    )
    signature = known if known is not None and less else found
    problems = dict(saved.get("problems") or {})
    problems.setdefault(signature.id, now.isoformat())
    return {
        "signature": signature.model_dump(mode="json"),
        "problems": dict(list(problems.items())[-MAX_PROBLEMS:]),
    }


def signature_of(incident: WatchIncident) -> Signature | None:
    saved = (incident.diagnosis or {}).get("signature")
    return Signature.model_validate(saved) if saved else None


def began(incident: WatchIncident) -> datetime:
    """When the problem it has now was first seen. One incident can go through several: a wrong
    image tag, then, once that is right, a missing variable."""
    signature = signature_of(incident)
    since = ((incident.diagnosis or {}).get("problems") or {}).get(
        signature.id if signature else ""
    )
    return datetime.fromisoformat(since) if since else _aware(incident.first_seen)


def changes_of(incident: WatchIncident) -> list[Change] | None:
    """What changed before it started. None: not looked up yet."""
    saved = (incident.diagnosis or {}).get("changes")
    return None if saved is None else [Change.model_validate(c) for c in saved]


def _type(diagnosis: Diagnosis) -> str:
    return diagnosis.title.rsplit(": ", 1)[-1][:64]


async def _times_before(
    session: AsyncSession, cluster_id: str, diagnosis: Diagnosis, now: datetime, org_id: str
) -> int:
    count = await session.scalar(
        select(func.count())
        .select_from(WatchIncident)
        .where(
            WatchIncident.org_id == org_id,
            WatchIncident.cluster_id == cluster_id,
            WatchIncident.workload == diagnosis.workload,
            WatchIncident.type == _type(diagnosis),
            WatchIncident.status == "resolved",
            WatchIncident.resolved_at >= now - RECURRENCE_WINDOW,
        )
    )
    return int(count or 0)


async def forget_old(session: AsyncSession, now: datetime, org_id: str = DEFAULT_ORG) -> None:
    old = await session.scalars(
        select(WatchIncident).where(
            WatchIncident.org_id == org_id,
            WatchIncident.status == "resolved",
            WatchIncident.resolved_at < now - KEEP_RESOLVED,
        )
    )
    for incident in old.all():
        await session.delete(incident)
    await session.commit()


async def drop_cluster(session: AsyncSession, keep: set[str], org_id: str = DEFAULT_ORG) -> None:
    """Incidents of clusters that are no longer watched (removed, or out of every project)."""
    for incident in await open_incidents(session, org_id=org_id):
        if incident.cluster_id not in keep:
            await session.delete(incident)
    await session.commit()


async def list_incidents(
    session: AsyncSession,
    status: str | None = None,
    cluster_id: str | None = None,
    since: datetime | None = None,
    limit: int = 100,
    org_id: str = DEFAULT_ORG,
) -> list[WatchIncident]:
    query = select(WatchIncident).where(WatchIncident.org_id == org_id)
    if status:
        query = query.where(WatchIncident.status == status)
    if cluster_id:
        query = query.where(WatchIncident.cluster_id == cluster_id)
    if since:
        query = query.where(WatchIncident.last_seen >= since)
    query = query.order_by(WatchIncident.status, WatchIncident.first_seen.desc()).limit(limit)
    return list((await session.scalars(query)).all())


async def during(
    session: AsyncSession,
    cluster_id: str,
    workloads: list[str],
    at: datetime,
    org_id: str = DEFAULT_ORG,
) -> dict[str, WatchIncident]:
    """The incident each workload was in at that moment, by workload. Watch looks every few
    minutes, so a problem someone investigated first may only be on record one round later."""
    latest = at + timedelta(minutes=(await load(session)).interval_minutes + 1)
    rows = await session.scalars(
        select(WatchIncident)
        .where(
            WatchIncident.org_id == org_id,
            WatchIncident.cluster_id == cluster_id,
            WatchIncident.workload.in_(workloads),
            WatchIncident.first_seen <= latest,
        )
        .order_by(WatchIncident.first_seen)
    )
    found: dict[str, WatchIncident] = {}
    for row in rows.all():
        if row.resolved_at is None or _aware(row.resolved_at) >= at:
            found.setdefault(row.workload, row)
    return found


def since_text(incident: Any, now: datetime) -> str:
    """``since 09:14 UTC`` today, ``since 19 Dec 09:14 UTC`` otherwise."""
    start = _aware(incident.first_seen).astimezone(UTC)
    same_day = start.date() == now.astimezone(UTC).date()
    return f"since {start:%H:%M} UTC" if same_day else f"since {start:%d %b %H:%M} UTC"


def times_text(count: int) -> str | None:
    if count < 2:
        return None
    word = {2: "Second", 3: "Third", 4: "Fourth", 5: "Fifth"}.get(count, f"{count}th")
    return f"{word} time in 7 days"
