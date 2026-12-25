"""Cluster Map API."""

import asyncio
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query

from kubeiq.auth.deps import CurrentUser, check
from kubeiq.clusters.base import ClusterNotFoundError
from kubeiq.clusters.errors import describe_error
from kubeiq.clusters.kube import InvalidPathError
from kubeiq.clusters.registry import ClusterRegistry, get_registry
from kubeiq.collectors.models import Scope
from kubeiq.network.models import NetworkCoverage
from kubeiq.network.service import coverage
from kubeiq.products.map.models import ClusterMap
from kubeiq.products.map.service import cluster_map

router = APIRouter(prefix="/map", tags=["map"])


@router.get("", response_model=ClusterMap)
async def get_map(
    registry: Annotated[ClusterRegistry, Depends(get_registry)],
    user: CurrentUser,
    cluster_id: Annotated[str, Query(min_length=1)],
    namespace: Annotated[str | None, Query()] = None,
) -> ClusterMap:
    check(user, "read", cluster_id, namespace or None)
    try:
        api = registry.api_client(cluster_id)
    except ClusterNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    with_logs = user.access.can("logs", cluster_id, namespace or None)
    scope = Scope(cluster_id=cluster_id, namespace=namespace or None)
    return await cluster_map(api, scope, with_logs)


@router.get("/network", response_model=NetworkCoverage)
async def get_network_layer(
    registry: Annotated[ClusterRegistry, Depends(get_registry)],
    user: CurrentUser,
    cluster_id: Annotated[str, Query(min_length=1)],
    namespace: Annotated[str | None, Query()] = None,
) -> NetworkCoverage:
    """The map's Network layer: what protects each workload's traffic, as it is now."""
    check(user, "read", cluster_id, namespace or None)
    try:
        api = registry.api_client(cluster_id)
        found = await asyncio.to_thread(coverage, api, namespace or None)
    except ClusterNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except InvalidPathError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=describe_error(exc)) from exc
    return found
