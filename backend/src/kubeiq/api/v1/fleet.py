"""Workload health per cluster: what the status bar, Overview and alerts all read."""

import asyncio
from collections.abc import Awaitable
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query

from kubeiq.auth.deps import CurrentUser, check
from kubeiq.clusters.base import ClusterNotFoundError
from kubeiq.clusters.errors import describe_error
from kubeiq.clusters.registry import ClusterRegistry, get_registry
from kubeiq.collectors.models import Scope
from kubeiq.health import service
from kubeiq.health.models import WorkloadHealth

router = APIRouter(prefix="/fleet", tags=["fleet"])


@router.get("/health", response_model=WorkloadHealth)
async def cluster_health(
    registry: Annotated[ClusterRegistry, Depends(get_registry)],
    user: CurrentUser,
    cluster_id: Annotated[str, Query(min_length=1)],
    namespace: Annotated[str | None, Query()] = None,
    fresh: bool = False,
) -> WorkloadHealth:
    """Failing and degraded workloads of a cluster, within what the caller may read.

    Without ``namespace`` a member who may read only some namespaces gets those, as one answer.
    """
    allowed = user.access.namespaces(cluster_id)
    if namespace or allowed is None:
        check(user, "read", cluster_id, namespace or None)
        scopes: list[str | None] = [namespace or None]
    else:
        if not allowed:
            raise HTTPException(status_code=403, detail="Your projects do not include this cluster")
        scopes = [*sorted(allowed)]
    try:
        api = registry.api_client(cluster_id)
    except ClusterNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    def look(ns: str | None) -> Awaitable[WorkloadHealth]:
        scope = Scope(cluster_id=cluster_id, namespace=ns)
        if user.access.can("logs", cluster_id, ns):
            return service.workload_health(api, scope, fresh)
        return service.workload_health(api, scope, fresh, with_logs=False)  # reasons quote logs

    try:
        parts = await asyncio.gather(*(look(ns) for ns in scopes))
    except Exception as exc:
        raise HTTPException(status_code=502, detail=describe_error(exc)) from exc
    return parts[0] if len(parts) == 1 else service.merge(cluster_id, list(parts))
