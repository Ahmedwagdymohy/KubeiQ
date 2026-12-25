"""Public links to incident reports (ADR 0029): the one route that opens them without signing in,
and the routes to make, list and revoke them."""

from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from kubeiq.agent.diagnosis import DiagnosisReport
from kubeiq.api.v1.investigations import find_diagnosis, readable
from kubeiq.auth import repository
from kubeiq.auth.deps import SignedInUser
from kubeiq.clusters import meta
from kubeiq.clusters.base import ClusterNotFoundError
from kubeiq.clusters.registry import ClusterRegistry, get_registry
from kubeiq.db.models import ReportShare, User
from kubeiq.db.session import get_session
from kubeiq.investigations import report
from kubeiq.settings.service import sharing_enabled
from kubeiq.sharing import service, snapshot
from kubeiq.sharing.models import (
    OpenedReport,
    OpenIn,
    ShareCreated,
    ShareIn,
    ShareOut,
    SharesOut,
)
from kubeiq.watch import service as watch

public = APIRouter(tags=["shares"])
router = APIRouter(tags=["shares"])

Session = Annotated[AsyncSession, Depends(get_session)]

# On every answer of the public route, refusals included.
_HEADERS = {
    "Cache-Control": "no-store",
    "Referrer-Policy": "no-referrer",
    "X-Robots-Tag": "noindex, nofollow, noarchive",
}


@public.post("/shared-report", response_model=OpenedReport)
async def open_report(
    body: OpenIn, request: Request, response: Response, session: Session
) -> OpenedReport:
    """The copy behind a link. The token comes in the body, so no address with it in ends up in a
    log. Who is asking is not looked at: a session or an API token changes nothing here."""
    # Behind the proxy this is the reader's own address (uvicorn --proxy-headers).
    if not service.opens.allow(request.client.host if request.client else ""):
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS,
            "Too many requests. Try again in a minute",
            headers={**_HEADERS, "Retry-After": "60"},
        )
    found = await service.open_link(session, body.token)
    if found is None:  # unknown, expired, revoked, turned off: nobody learns which
        raise HTTPException(status.HTTP_404_NOT_FOUND, "This link does not work", headers=_HEADERS)
    response.headers.update(_HEADERS)
    return found


def _out(row: ReportShare, creator: User, works: bool) -> ShareOut:
    return ShareOut(
        id=row.id,
        title=row.title,
        investigation_id=row.investigation_id,
        incident_id=row.incident_id,
        created_by=creator.username,
        created_at=row.created_at,
        expires_at=row.expires_at,
        last_opened_at=row.last_opened_at,
        works=works,
    )


@router.get("/shares", response_model=SharesOut)
async def list_shares(user: SignedInUser, session: Session) -> SharesOut:
    """The caller's links that have not expired; everybody's for admins."""
    await service.forget_expired(session)
    owner = await repository.user_row(session, user.user_id, user.username)
    rows = await service.list_links(session, None if user.is_admin else owner.id)
    return SharesOut(
        enabled=await sharing_enabled(session),
        items=[_out(r, u, await service.stands(session, r, u)) for r, u in rows],
    )


@router.post(
    "/investigations/{investigation_id}/shares",
    response_model=ShareCreated,
    status_code=status.HTTP_201_CREATED,
)
async def create_share(
    investigation_id: str,
    body: ShareIn,
    user: SignedInUser,
    session: Session,
    registry: Annotated[ClusterRegistry, Depends(get_registry)],
) -> ShareCreated:
    """Copy the report as it is now, without what a stranger must not see, and make a link to it."""
    investigation = await readable(session, user, investigation_id)
    if not await sharing_enabled(session):
        raise HTTPException(
            status.HTTP_409_CONFLICT, "Public links are off. An admin can allow them"
        )
    if not investigation.report:
        raise HTTPException(status.HTTP_409_CONFLICT, "This investigation has no result to share")
    cluster_id = investigation.cluster_id

    def may_read(namespace: str | None) -> bool:
        return user.access.can("investigate", cluster_id, namespace)

    if body.incident_id is not None:
        diagnosis = find_diagnosis(investigation, body.incident_id)
        if not may_read(snapshot.namespace_of(diagnosis.workload)):
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Incident not found")
    await service.forget_expired(session)
    owner = await repository.user_row(session, user.user_id, user.username)
    if len(await service.list_links(session, owner.id)) >= service.MAX_PER_USER:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            f"You have {service.MAX_PER_USER} links, the most allowed. Revoke one first",
        )

    found = snapshot.readable_part(DiagnosisReport.model_validate(investigation.report), may_read)
    workloads = [d.workload for d in found.diagnoses]
    at = report.scan_time(investigation)
    incidents = await watch.during(session, cluster_id, workloads, at)
    name = (await meta.get(session, cluster_id)).display_name
    try:
        cluster = registry.get_cluster(cluster_id)
        name, server = name or snapshot.cluster_name(cluster.name), cluster.server
    except ClusterNotFoundError:
        name, server = name or snapshot.cluster_name(cluster_id.split(":", 1)[-1]), None
    # Without Team Memory: how it ended before names people, and notes were not written for this.
    full = report.build(
        investigation,
        found,
        name,
        {w: i for w, i in incidents.items() if may_read(i.namespace)},
        datetime.now(UTC),
        body.incident_id,
    )
    copy = snapshot.take(full, may_read, server)
    row, token = await service.create(
        session, owner, cluster_id, investigation.namespace, investigation.id, body, copy
    )
    count = len(copy.issues)
    await repository.record(
        session,
        user.username,
        "report.share.create",
        target=row.title,
        cluster_id=cluster_id,
        namespace=investigation.namespace,
        detail=f"{count} issue{'' if count == 1 else 's'}, expires {row.expires_at:%Y-%m-%d}",
    )
    return ShareCreated(**_out(row, owner, True).model_dump(), token=token)


@router.delete("/shares/{share_id}", status_code=status.HTTP_204_NO_CONTENT)
async def revoke_share(share_id: str, user: SignedInUser, session: Session) -> None:
    row = await session.get(ReportShare, share_id)
    owner = await repository.user_row(session, user.user_id, user.username)
    if row is None or not (user.is_admin or row.user_id == owner.id):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Link not found")
    title, cluster_id, namespace = row.title, row.cluster_id, row.namespace
    creator = await session.get(User, row.user_id)
    await session.delete(row)
    await session.commit()
    others = creator is not None and creator.id != owner.id
    await repository.record(
        session,
        user.username,
        "report.share.revoke",
        target=title,
        cluster_id=cluster_id,
        namespace=namespace,
        detail=f"Made by {creator.username}" if creator and others else None,
    )
