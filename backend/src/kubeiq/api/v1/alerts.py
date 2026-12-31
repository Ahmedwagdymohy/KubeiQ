"""Alert intake (ADR 0024): the public endpoint alerts are delivered to, the sources behind it
(admins), and the alerts themselves (everyone, within their access)."""

import asyncio
from datetime import UTC, datetime, timedelta
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from kubeiq.auth import repository as audit
from kubeiq.auth.deps import AdminUser, CurrentUser, require_admin
from kubeiq.core.bodies import read_limited
from kubeiq.db.models import AlertSource
from kubeiq.db.session import get_session
from kubeiq.intake import senders, service
from kubeiq.intake.engine import Intake
from kubeiq.intake.models import (
    SIGNATURE_IS_ENOUGH,
    AlertOut,
    SourceAlertOut,
    SourceCreated,
    SourceIn,
    SourceOut,
)
from kubeiq.settings.crypto import SecretError, decrypt
from kubeiq.watch import service as watch

public = APIRouter(tags=["alerts"])
router = APIRouter(tags=["alerts"])
admin = APIRouter(
    prefix="/settings/alert-sources", tags=["alerts"], dependencies=[Depends(require_admin)]
)

Session = Annotated[AsyncSession, Depends(get_session)]

MAX_BODY = 512 * 1024
BODY_SECONDS = 10


def get_intake(request: Request) -> Intake:
    intake: Intake = request.app.state.intake
    return intake


IntakeDep = Annotated[Intake, Depends(get_intake)]


# --- Delivery ----------------------------------------------------------------------------------

_ACCEPTED = {"status": "accepted"}  # the same whatever comes of it: nothing about the cluster


@public.post("/alerts/{source_id}", status_code=status.HTTP_202_ACCEPTED)
async def deliver(
    source_id: str, request: Request, session: Session, intake: IntakeDep
) -> dict[str, str]:
    """The tools post here with the source's own secret. It opens nothing else, and nothing else
    opens this. Rootly and incident.io sign what they send in place of the secret."""
    scheme, _, value = request.headers.get("authorization", "").partition(" ")
    value = value.strip()
    by_secret = scheme.lower() == "bearer" and value.startswith(service.PREFIX)
    if by_secret and len(value) <= 100:
        source = await service.authenticate(session, source_id, value)
        if source is None:
            if known := await service.find(session, source_id):
                reason = "The secret is wrong or was replaced"
                await service.refused(session, known, "secret", reason)
            raise _unknown()
        proven = True
    else:
        source = await _signing_source(session, source_id, request)
        proven = False  # until the signature is checked, below

    allowance = service.events if source.kind == "falco" else service.deliveries
    # Counted for those who proved who they are: a stranger must not use up a source's share.
    if proven and not allowance.allow(source.id):
        await service.refused(session, source, "rate", "Too many deliveries in a minute")
        raise _too_many()
    signing, source_id, kind, enabled = (
        source.signing_secret,
        source.id,
        source.kind,
        source.enabled,
    )
    # The sender decides how fast the body comes; do not hold a connection meanwhile.
    await session.close()
    try:
        raw = await read_limited(request, MAX_BODY, BODY_SECONDS)
    except TimeoutError as exc:
        raise HTTPException(status.HTTP_408_REQUEST_TIMEOUT, "The body took too long") from exc
    if raw is None:
        size = f"{MAX_BODY // 1024} KiB"
        await service.refused(session, source, "size", f"A delivery was larger than {size}")
        raise HTTPException(status.HTTP_413_CONTENT_TOO_LARGE, f"The most is {size}")
    if signing is not None:
        await _check_signature(session, source, signing, raw, request)
    elif not proven:
        raise _unknown()
    if not proven and not allowance.allow(source_id):
        await service.refused(session, source, "rate", "Too many deliveries in a minute")
        raise _too_many()
    if not enabled:
        return _ACCEPTED  # paused: a refusal would make the sender retry, or give up for good

    now = datetime.now(UTC)
    try:
        # In a thread: the largest body allowed takes long enough to parse to hold others up.
        items, left_out = await asyncio.to_thread(senders.parse, kind, raw, now)  # type: ignore[arg-type]
    except senders.PayloadError as exc:
        await service.refused(session, source, "payload", str(exc))
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from exc
    if left_out:
        reason = (
            f"{left_out} alerts of one delivery were left out: {senders.MAX_ALERTS} is the most"
        )
        await service.refused(session, source, "many", reason)
    if kind == "pagerduty" and items and items[0].at < now - service.STALE:
        # Signed requests carry no time of their own, only the event's. PagerDuty gives up long
        # before this, so an older one is a copy.
        await service.refused(session, source, "old", "A delivery was too old to be a retry")
        return _ACCEPTED
    try:
        if await service.take(session, source_id, items, now):
            intake.wake()
    except IntegrityError as exc:  # the source was removed a moment ago
        raise _unknown() from exc
    return _ACCEPTED


def _too_many() -> HTTPException:
    return HTTPException(
        status.HTTP_429_TOO_MANY_REQUESTS,
        "Too many deliveries. Slow down",
        headers={"Retry-After": "60"},
    )


def _unknown() -> HTTPException:
    return HTTPException(
        status.HTTP_401_UNAUTHORIZED,
        "Unknown alert source or wrong secret",
        headers={"WWW-Authenticate": "Bearer"},
    )


async def _check_signature(
    session: AsyncSession, source: AlertSource, signing: str, raw: bytes, request: Request
) -> None:
    try:
        secret = decrypt(signing)
    except SecretError as exc:
        reason = "The saved signing secret cannot be read any more. Enter it again"
        await service.refused(session, source, "key", reason)
        raise _unknown() from exc
    headers = {name.lower(): value for name, value in request.headers.items()}
    if not senders.signed(source.kind, secret, raw, headers, datetime.now(UTC)):
        reason = "The signature is missing or wrong. Check the signing secret"
        await service.refused(session, source, "signature", reason)
        raise _unknown()


async def _signing_source(session: AsyncSession, source_id: str, request: Request) -> AlertSource:
    """The source of a delivery that carries a signature and no secret. Only for the tools that
    cannot send a header of ours, only when their signing secret is saved, and nothing is
    believed before the signature is checked."""
    source = await service.find(session, source_id)
    if (
        source is None
        or source.kind not in SIGNATURE_IS_ENOUGH
        or source.signing_secret is None
        or not request.headers.get(senders.SIGNATURE_HEADER[source.kind])
    ):
        raise _unknown()
    return source


# --- Reading -----------------------------------------------------------------------------------


async def _with_incidents(session: AsyncSession, alerts: list[AlertOut]) -> None:
    """Watch may have opened its incident after the diagnosis: link it as soon as there is one."""
    if not any(a.workload and a.status == "firing" and not a.incident_id for a in alerts):
        return
    incidents = {(i.cluster_id, i.workload): i.id for i in await watch.open_incidents(session)}
    for alert in alerts:
        if alert.status == "firing" and alert.cluster_id and alert.workload:
            alert.incident_id = (
                incidents.get((alert.cluster_id, alert.workload)) or alert.incident_id
            )


@router.get("/alerts", response_model=list[AlertOut])
async def list_alerts(
    session: Session,
    user: CurrentUser,
    cluster_id: Annotated[str | None, Query(max_length=512)] = None,
    investigation_id: Annotated[str | None, Query(max_length=36)] = None,
    hours: Annotated[int, Query(ge=1, le=336)] = 24,
    limit: Annotated[int, Query(ge=1, le=200)] = 100,
) -> list[AlertOut]:
    """Alerts about what the caller may read, newest first. One that matched nothing has no
    cluster to check, so only admins see it, on the source's page."""
    clusters = user.access.clusters("investigate")
    if cluster_id:
        clusters = {cluster_id} if clusters is None or cluster_id in clusters else set()
    rows = await service.recent(
        session,
        clusters=clusters,
        investigation_id=investigation_id,
        since=None if investigation_id else datetime.now(UTC) - timedelta(hours=hours),
        limit=2000,
    )
    visible = [
        service.alert_view(alert, source)
        for alert, source in rows
        if alert.cluster_id and user.access.can("investigate", alert.cluster_id, alert.namespace)
    ][:limit]
    await _with_incidents(session, visible)
    return visible


# --- Sources (admins) --------------------------------------------------------------------------


async def _source(session: AsyncSession, source_id: str) -> AlertSource:
    row = await session.get(AlertSource, source_id)
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Alert source not found")
    return row


async def _check_clusters(session: AsyncSession, body: SourceIn, saved: list[str]) -> None:
    """New clusters must be in a project; one that left its project may stay on the source."""
    known = await audit.project_clusters(session) | set(saved)
    if any(s.cluster_id not in known for s in body.scopes):
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT, "Choose clusters that are in a project"
        )


def _covers(row: AlertSource) -> str:
    parts = []
    for scope in service.scopes_of(row):
        name = scope.cluster_id.partition(":")[2] or scope.cluster_id
        parts.append(f"{name} ({', '.join(scope.namespaces) or 'all namespaces'})")
    return ", ".join(parts)[:500]


@admin.get("", response_model=list[SourceOut])
async def list_sources(session: Session) -> list[SourceOut]:
    counts = await service.counts(session)
    return [service.view(r, counts.get(r.id, (0, 0))) for r in await service.list_sources(session)]


def _taken(name: str) -> HTTPException:
    return HTTPException(status.HTTP_409_CONFLICT, f"There is already a source named {name}")


@admin.post("", response_model=SourceCreated, status_code=status.HTTP_201_CREATED)
async def create_source(body: SourceIn, session: Session, user: AdminUser) -> SourceCreated:
    await _check_clusters(session, body, [])
    if len(await service.list_sources(session)) >= service.MAX_SOURCES:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            f"There are {service.MAX_SOURCES} sources, the most allowed. Remove one first",
        )
    try:
        row, secret = await service.create(session, body, user.username)
    except IntegrityError as exc:
        await session.rollback()
        raise _taken(body.name) from exc
    detail = f"{row.kind}, {_covers(row)}, secret ends in {row.hint}"
    await audit.record(
        session, user.username, "alerts.source.create", target=row.name, detail=detail
    )
    return SourceCreated(**service.view(row).model_dump(), secret=secret)


@admin.put("/{source_id}", response_model=SourceOut)
async def save_source(
    source_id: str, body: SourceIn, session: Session, user: AdminUser, intake: IntakeDep
) -> SourceOut:
    row = await _source(session, source_id)
    if body.kind != row.kind:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT, "Add a new source for another tool"
        )
    await _check_clusters(session, body, [s.cluster_id for s in service.scopes_of(row)])
    paused, name = row.enabled and not body.enabled, row.name
    resumed = body.enabled and not row.enabled
    try:
        await service.save(session, row, body)
    except IntegrityError as exc:
        await session.rollback()
        raise _taken(body.name) from exc
    detail = "Paused" if paused else "Resumed" if resumed else _covers(row)
    if body.signing_secret is not None:
        detail += ", signing secret " + ("saved" if row.signing_secret else "removed")
    if row.use_model:
        detail += ", with the model"
    if name != row.name:
        detail += f", was named {name}"
    await audit.record(
        session, user.username, "alerts.source.update", target=row.name, detail=detail
    )
    intake.wake()
    return service.view(row, (await service.counts(session)).get(row.id, (0, 0)))


@admin.post("/{source_id}/secret", response_model=SourceCreated)
async def replace_secret(source_id: str, session: Session, user: AdminUser) -> SourceCreated:
    """A new secret; the old one stops working at once."""
    row = await _source(session, source_id)
    old = row.hint
    secret = await service.new_secret(session, row)
    detail = f"Ends in {row.hint}; the one ending in {old} stopped working"
    await audit.record(
        session, user.username, "alerts.source.secret", target=row.name, detail=detail
    )
    return SourceCreated(**service.view(row).model_dump(), secret=secret)


@admin.delete("/{source_id}", status_code=status.HTTP_204_NO_CONTENT)
async def remove_source(source_id: str, session: Session, user: AdminUser) -> None:
    row = await _source(session, source_id)
    name, hint = row.name, row.hint
    await service.remove(session, row)
    detail = f"Its secret ended in {hint}"
    await audit.record(session, user.username, "alerts.source.delete", target=name, detail=detail)


@admin.get("/{source_id}/alerts", response_model=list[SourceAlertOut])
async def source_alerts(
    source_id: str, session: Session, limit: Annotated[int, Query(ge=1, le=200)] = 50
) -> list[SourceAlertOut]:
    """What this source sent, matched or not, with the labels to adjust the mapping by."""
    await _source(session, source_id)
    rows = await service.recent(session, source_id=source_id, limit=limit)
    alerts = [service.source_alert_view(alert, source) for alert, source in rows]
    await _with_incidents(session, list(alerts))
    return alerts
