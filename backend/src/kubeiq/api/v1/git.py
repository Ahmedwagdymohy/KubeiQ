"""Git connections (Settings, admins only) and the commits behind a workload (ADR 0051)."""

from datetime import UTC, datetime, timedelta
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from kubeiq.auth import repository as audit
from kubeiq.auth.deps import AdminUser, CurrentUser, check, require_admin
from kubeiq.clusters.base import ClusterNotFoundError
from kubeiq.clusters.errors import describe_error
from kubeiq.clusters.registry import ClusterRegistry, get_registry
from kubeiq.db.session import get_session
from kubeiq.git import connections, service
from kubeiq.git.connections import ConnectionIn, ConnectionOut, TestResult
from kubeiq.git.service import RecentCommits
from kubeiq.gitops import service as gitops

admin = APIRouter(prefix="/settings/git", tags=["settings"], dependencies=[Depends(require_admin)])
router = APIRouter(prefix="/git", tags=["git"])
Session = Annotated[AsyncSession, Depends(get_session)]
Registry = Annotated[ClusterRegistry, Depends(get_registry)]


@admin.get("", response_model=list[ConnectionOut])
async def list_connections(session: Session) -> list[ConnectionOut]:
    return [connections.view(r) for r in await connections.rows(session)]


async def _save(
    body: ConnectionIn, session: AsyncSession, user: str, connection_id: str | None
) -> ConnectionOut:
    try:
        row, created = await connections.save(session, body, user, datetime.now(UTC), connection_id)
    except connections.InvalidConnectionError as exc:
        missing = connection_id is not None and "no such" in str(exc)
        code = status.HTTP_404_NOT_FOUND if missing else status.HTTP_422_UNPROCESSABLE_CONTENT
        raise HTTPException(code, str(exc)) from exc
    except IntegrityError as exc:
        await session.rollback()
        raise HTTPException(
            status.HTTP_409_CONFLICT, "Another connection has this name. Pick a different one"
        ) from exc
    result = connections.view(row)
    detail = (
        f"{result.provider} {result.host}"
        + (f", only {', '.join(result.owners)}" if result.owners else "")
        + (", may open pull requests" if result.pull_requests else ", read only")
        + ("" if body.token else ", same token")
    )
    action = "settings.git.add" if created else "settings.git.edit"
    await audit.record(session, user, action, target=result.name, detail=detail)
    return result


@admin.post("", response_model=ConnectionOut, status_code=status.HTTP_201_CREATED)
async def add_connection(body: ConnectionIn, session: Session, user: AdminUser) -> ConnectionOut:
    return await _save(body, session, user.username, None)


@admin.put("/{connection_id}", response_model=ConnectionOut)
async def edit_connection(
    connection_id: str, body: ConnectionIn, session: Session, user: AdminUser
) -> ConnectionOut:
    return await _save(body, session, user.username, connection_id)


@admin.delete("/{connection_id}", status_code=status.HTTP_204_NO_CONTENT)
async def remove_connection(connection_id: str, session: Session, user: AdminUser) -> None:
    row = await connections.remove(session, connection_id)
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "There is no such connection")
    service.forget()
    await audit.record(session, user.username, "settings.git.remove", target=row.name)


@admin.post("/{connection_id}/test", response_model=TestResult)
async def test_connection(connection_id: str, session: Session, user: AdminUser) -> TestResult:
    """Ask the host who the token is. Sends the token only to the host it was saved for."""
    row = await connections.find(session, connection_id)
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "There is no such connection")
    name = row.name
    result = await connections.test(session, row)
    await audit.record(
        session,
        user.username,
        "settings.git.test",
        target=name,
        detail=result.message,
        ok=result.ok,
    )
    return result


@router.get("/commits", response_model=RecentCommits)
async def workload_commits(
    registry: Registry,
    session: Session,
    user: CurrentUser,
    cluster_id: Annotated[str, Query(min_length=1, max_length=255)],
    namespace: Annotated[str, Query(max_length=63, pattern=r"^[a-z0-9]([a-z0-9-]*[a-z0-9])?$")],
    kind: Annotated[str, Query(min_length=1, max_length=63, pattern=r"^[A-Za-z]+$")],
    name: Annotated[str, Query(min_length=1, max_length=253, pattern=r"^[A-Za-z0-9._:@-]+$")],
    days: Annotated[int, Query(ge=1, le=30)] = 7,
) -> RecentCommits:
    """Recent commits, with their pull requests, in the folder a workload is delivered from. For
    whoever may read the workload: which repository that is comes from the cluster, never from
    the caller."""
    check(user, "read", cluster_id, namespace)
    try:
        api = registry.api_client(cluster_id)
    except ClusterNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    try:
        state = await gitops.state_of(cluster_id, api)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=describe_error(exc)) from exc
    owner = gitops.owner_in(state, kind, namespace, name)
    app = gitops.app_of(state, owner) if owner else None
    if app is None:
        return RecentCommits(connected=False, note="No GitOps app delivers this workload")
    if app.source.kind != "git":
        return RecentCommits(connected=False, note="The app's source is not a Git repository")
    since = datetime.now(UTC) - timedelta(days=days)
    target = app.source.target if app.source.target not in (None, "HEAD") else None
    return await service.recent(session, app.source.repo, app.source.path, target, since)
