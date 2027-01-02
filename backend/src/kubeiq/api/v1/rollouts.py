"""Deployment verification (/api/v1/rollouts, ADR 0052): the rollouts Watch saw and whether each
workload stayed healthy, within the caller's access."""

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.ext.asyncio import AsyncSession

from kubeiq.auth.deps import CurrentUser, check, org_of
from kubeiq.db.session import get_session
from kubeiq.rollouts import service
from kubeiq.rollouts.models import RolloutOut

router = APIRouter(prefix="/rollouts", tags=["rollouts"])

Namespace = Annotated[str, Query(max_length=63, pattern=r"^[a-z0-9]([a-z0-9-]*[a-z0-9])?$")]
Workload = Annotated[str, Query(max_length=512, pattern=r"^[A-Za-z]+/[a-z0-9.-]+/[A-Za-z0-9._-]+$")]


@router.get("", response_model=list[RolloutOut])
async def list_rollouts(
    user: CurrentUser,
    session: Annotated[AsyncSession, Depends(get_session)],
    cluster_id: Annotated[str, Query(min_length=1, max_length=255)],
    namespace: Namespace | None = None,
    workload: Workload | None = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 100,
) -> list[RolloutOut]:
    """Newest first. Without a namespace: every namespace the caller may read."""
    if workload:
        namespace = workload.split("/")[1]
    if namespace:
        check(user, "read", cluster_id, namespace)
    elif not user.access.namespaces(cluster_id) and user.access.namespaces(cluster_id) is not None:
        raise HTTPException(status_code=403, detail="Your projects do not include this cluster")
    readable = None if namespace else user.access.namespaces(cluster_id)
    rows = await service.recent(
        session, cluster_id, namespace, workload, limit, readable, org_of(user)
    )
    return service.kept(rows, lambda verb, ns: user.access.can(verb, cluster_id, ns))
