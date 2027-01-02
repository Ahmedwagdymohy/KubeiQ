"""Log sources: Settings for admins, and history for whoever may read a namespace's logs."""

from datetime import UTC, datetime, timedelta
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, ValidationError
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from kubeiq.auth import repository as audit
from kubeiq.auth.deps import AdminUser, CurrentUser, check, require_admin
from kubeiq.db.session import get_session
from kubeiq.logsources import queries, service
from kubeiq.logsources.http import SourceError
from kubeiq.logsources.models import (
    MAX_LINES,
    Coverage,
    HistoryQuery,
    Kind,
    LogSourceIn,
    LogSourceOut,
    TestResult,
)

admin = APIRouter(
    prefix="/settings/log-sources", tags=["settings"], dependencies=[Depends(require_admin)]
)
router = APIRouter(prefix="/logs", tags=["logs"])
Session = Annotated[AsyncSession, Depends(get_session)]

RANGES: dict[str, timedelta] = {
    "1h": timedelta(hours=1),
    "6h": timedelta(hours=6),
    "24h": timedelta(hours=24),
    "7d": timedelta(days=7),
}


@admin.get("", response_model=list[LogSourceOut])
async def list_sources(session: Session) -> list[LogSourceOut]:
    return [service.view(row) for row in await service.rows(session)]


async def _save(
    session: AsyncSession, body: LogSourceIn, user: AdminUser, source_id: str | None
) -> LogSourceOut:
    try:
        row, created = await service.save(session, body, user.username, source_id)
    except service.LogSourceError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from exc
    except LookupError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
    except IntegrityError as exc:
        await session.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, "It was added just now. Reload") from exc
    result = service.view(row)
    covers = ", ".join(result.clusters) if result.clusters else "every cluster"
    await audit.record(
        session,
        user.username,
        "settings.log_source.add" if created else "settings.log_source.edit",
        target=result.name,
        detail=f"{result.kind} at {result.url}, for {covers}",
    )
    return result


@admin.post("", response_model=LogSourceOut, status_code=status.HTTP_201_CREATED)
async def add_source(body: LogSourceIn, session: Session, user: AdminUser) -> LogSourceOut:
    return await _save(session, body, user, None)


class TestIn(BaseModel):
    source: LogSourceIn
    id: str | None = None  # the saved source being edited: its secret is used when none is typed


@admin.post("/test", response_model=TestResult)
async def test_form(body: TestIn, session: Session) -> TestResult:
    """Try what is in the form. Nothing is saved."""
    return await service.test_draft(session, body.source, body.id)


@admin.put("/{source_id}", response_model=LogSourceOut)
async def edit_source(
    source_id: str, body: LogSourceIn, session: Session, user: AdminUser
) -> LogSourceOut:
    return await _save(session, body, user, source_id)


@admin.post("/{source_id}/test", response_model=TestResult)
async def test_source(source_id: str, session: Session) -> TestResult:
    row = await service.find(session, source_id)
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "There is no such log source")
    return await service.test(row)


@admin.delete("/{source_id}", status_code=status.HTTP_204_NO_CONTENT)
async def remove_source(source_id: str, session: Session, user: AdminUser) -> None:
    row = await service.remove(session, source_id)
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "There is no such log source")
    await audit.record(session, user.username, "settings.log_source.remove", target=row.name)


# ---------- History, for the log view ----------


class StoredLogs(BaseModel):
    """Lines from the store, each with the timestamp Kubernetes would put before it."""

    source: str
    kind: Kind
    container: str | None = None
    lines: list[str]
    truncated: bool


@router.get("/coverage", response_model=Coverage)
async def coverage(
    session: Session, user: CurrentUser, cluster_id: Annotated[str, Query(min_length=1)]
) -> Coverage:
    """Whether earlier logs can be read for this cluster. Says nothing else about the source."""
    allowed = user.access.clusters()
    if allowed is not None and cluster_id not in allowed:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Your projects do not include this cluster")
    return await service.coverage(session, cluster_id)


@router.get("/history", response_model=StoredLogs)
async def history(
    session: Session,
    user: CurrentUser,
    cluster_id: Annotated[str, Query(min_length=1)],
    namespace: str,
    pod: str,
    container: str | None = None,
    last: Literal["1h", "6h", "24h", "7d"] = "1h",
    limit: Annotated[int, Query(ge=1, le=MAX_LINES)] = 500,
) -> StoredLogs:
    """The newest lines a pod wrote in the last hour, day or week, from the log source that
    covers the cluster. Also for a pod that is gone. KubeiQ writes the store's query itself."""
    check(user, "logs", cluster_id, namespace)
    end = datetime.now(UTC)
    try:
        query = HistoryQuery(
            namespace=namespace,
            pod=pod,
            container=container or None,
            start=end - RANGES[last],
            end=end,
            limit=limit,
        )
    except ValidationError as exc:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT, "Not a namespace, pod or container name"
        ) from exc
    row = await service.covering(session, cluster_id)
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No log source covers this cluster")
    try:
        found = await service.history(row, query, cluster_id)
    except SourceError as exc:
        # What the store itself said stays with admins (Settings, Test).
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, f"{row.name}: {exc}") from exc
    return StoredLogs(
        source=found.source,
        kind=found.kind,
        container=container or None,
        lines=[f"{queries.stamp(line.at)} {line.text}" for line in found.lines],
        truncated=found.truncated,
    )
