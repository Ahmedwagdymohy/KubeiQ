"""Making a public link to a report (ADR 0029). api/v1/shares.py opens, lists and revokes them."""

from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from kubeiq.agent.diagnosis import DiagnosisReport
from kubeiq.auth import repository
from kubeiq.auth.deps import SignedInUser
from kubeiq.clusters import meta
from kubeiq.clusters.base import ClusterNotFoundError
from kubeiq.clusters.registry import ClusterRegistry, get_registry
from kubeiq.db.session import get_session
from kubeiq.investigations import report
from kubeiq.investigations.reading import find_diagnosis, readable
from kubeiq.settings.service import sharing_enabled
from kubeiq.sharing import service, snapshot
from kubeiq.sharing.models import ShareCreated, ShareIn
from kubeiq.watch import service as watch

router = APIRouter(tags=["shares"])

Session = Annotated[AsyncSession, Depends(get_session)]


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
    return ShareCreated(**service.to_out(row, owner, True).model_dump(), token=token)
