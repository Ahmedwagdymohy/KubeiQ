"""Watch: its settings (admins) and the incidents it keeps (everyone, within their access)."""

from datetime import UTC, datetime, timedelta
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from kubeiq.auth import repository as audit
from kubeiq.auth.deps import AdminUser, CurrentUser
from kubeiq.core.config import get_settings
from kubeiq.db.session import get_session
from kubeiq.memory import service as memory
from kubeiq.settings.ai import effective_settings
from kubeiq.watch import engine, service
from kubeiq.watch.models import IncidentOut, WatchSettings, WatchStatus

router = APIRouter(tags=["watch"])
Session = Annotated[AsyncSession, Depends(get_session)]


async def _status(session: AsyncSession) -> WatchStatus:
    saved = await service.load(session)
    settings = await effective_settings(session, get_settings())
    return WatchStatus(
        **saved.model_dump(),
        last_scan=engine.last_scan,
        model_available=bool(settings.llm_model),
    )


@router.get("/watch", response_model=WatchStatus)
async def get_watch(session: Session, _: CurrentUser) -> WatchStatus:
    return await _status(session)


@router.put("/watch", response_model=WatchStatus)
async def put_watch(body: WatchSettings, session: Session, admin: AdminUser) -> WatchStatus:
    await service.save(session, body)
    state = "on" if body.enabled else "off"
    detail = f"{state}, every {body.interval_minutes} min" + (
        ", with the model" if body.use_model else ""
    )
    await audit.record(session, admin.username, "settings.watch", detail=detail)
    return await _status(session)


@router.get("/incidents", response_model=list[IncidentOut])
async def list_incidents(
    session: Session,
    user: CurrentUser,
    status: Annotated[Literal["open", "resolved"] | None, Query()] = None,
    cluster_id: Annotated[str | None, Query()] = None,
    hours: Annotated[int, Query(ge=1, le=720)] = 24,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
) -> list[IncidentOut]:
    """Open incidents, and the ones resolved in the last ``hours``. Only what the caller may
    read: their clusters, and inside a cluster their namespaces."""
    since = datetime.now(UTC) - timedelta(hours=hours)
    rows = await service.list_incidents(session, status, cluster_id, None, 500)
    clusters = user.access.clusters("investigate")
    visible = []
    for row in rows:
        if clusters is not None and row.cluster_id not in clusters:
            continue
        if not user.access.can("investigate", row.cluster_id, row.namespace):
            continue
        resolved_at = row.resolved_at
        if row.status == "resolved" and resolved_at is not None:
            when = resolved_at if resolved_at.tzinfo else resolved_at.replace(tzinfo=UTC)
            if when < since:
                continue
        incident = IncidentOut.model_validate(row)
        # A node, or another namespace, may be outside what this reader is allowed to see.
        incident.changes = [
            c
            for c in service.changes_of(row) or []
            if user.access.can("read", row.cluster_id, c.namespace)
        ]
        visible.append((row, incident))
    shown = visible[:limit]
    asks = [
        memory.Ask(row.id, row.cluster_id, service.signature_of(row), service.began(row))
        for row, _ in shown
    ]
    earlier = await memory.recall(session, user.access, asks)
    ended = await memory.endings(
        session, user.access, [row.id for row, _ in shown if row.status == "resolved"]
    )
    for row, incident in shown:
        incident.memory, incident.resolution = earlier.get(row.id), ended.get(row.id)
    return [incident for _, incident in shown]
