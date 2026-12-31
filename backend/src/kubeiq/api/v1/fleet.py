"""Workload health per cluster: what the status bar, Overview and alerts all read. And the
questions asked of every cluster at once: search, inventory and compare (ADR 0053)."""

import asyncio
from collections.abc import AsyncIterator, Awaitable
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query
from kubernetes.client import ApiClient
from sqlalchemy.ext.asyncio import AsyncSession

from kubeiq.auth.deps import CurrentUser, LoginThrottle, check
from kubeiq.clusters.base import ClusterNotFoundError, ClusterStatus
from kubeiq.clusters.errors import describe_error
from kubeiq.clusters.kube import InvalidPathError, resource_path
from kubeiq.clusters.registry import ClusterRegistry, get_registry
from kubeiq.collectors.models import Scope
from kubeiq.db.session import get_session
from kubeiq.fleet import clusters as fleet_clusters
from kubeiq.fleet import compare, inventory, search
from kubeiq.health import service
from kubeiq.health.models import WorkloadHealth

router = APIRouter(prefix="/fleet", tags=["fleet"])

# ``fresh=true`` skips the short caches and reads the cluster again. Per person, so that asking
# for it in a loop cannot keep the clusters and the threads busy: past this the cached answer,
# at most some seconds old, is given.
fresh_reads = LoginThrottle(limit=6, window=60)


def _fresh(user_id: str, asked: bool) -> bool:
    return asked and fresh_reads.allow(user_id)


async def _turn(user: CurrentUser) -> AsyncIterator[None]:
    """A question to the whole fleet: a few per person at a time (``fleet.clusters.turn``)."""
    try:
        async with fleet_clusters.turn(user.user_id):
            yield
    except fleet_clusters.BusyError as exc:
        raise HTTPException(status_code=429, detail=str(exc)) from exc


Turn = Depends(_turn)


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
    fresh = _fresh(user.user_id, fresh)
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


Session = Annotated[AsyncSession, Depends(get_session)]
NOT_YOURS = "Your projects do not include this cluster"


def _namespace(value: str | None) -> str | None:
    """A namespace as typed, or None. Refused when it could not be one."""
    name = (value or "").strip()
    if not name:
        return None
    try:
        resource_path("", "v1", "pods", name)
    except InvalidPathError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return name


@router.get("/search", dependencies=[Turn], response_model=search.SearchResult)
async def fleet_search(
    registry: Annotated[ClusterRegistry, Depends(get_registry)],
    user: CurrentUser,
    session: Session,
    q: Annotated[str, Query(max_length=100)] = "",
    kind: Annotated[str | None, Query(max_length=64)] = None,
    namespace: Annotated[str | None, Query(max_length=63)] = None,
    label: Annotated[str | None, Query(max_length=400)] = None,
    cluster_id: Annotated[list[str] | None, Query()] = None,
) -> search.SearchResult:
    """Objects by name in every cluster of the caller's projects, within what they may read in
    each: someone limited to some namespaces gets those, and no cluster-wide kinds. Names and
    kinds only, read as metadata. A cluster that fails or is slow is listed as such."""
    text = q.strip().lower()
    try:
        wanted = search.Wanted(
            text, search.kinds_named(kind), _namespace(namespace), search.selector(label)
        )
    except search.InvalidSearchError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if len(text) < 2 and not wanted.selector:
        raise HTTPException(status_code=422, detail="Type at least two letters, or give a label")
    clusters = await fleet_clusters.readable(registry, user, session)
    if cluster_id:
        if set(cluster_id) - {c.id for c in clusters}:
            raise HTTPException(status_code=403, detail=NOT_YOURS)
        clusters = [c for c in clusters if c.id in cluster_id]
    return await search.search(registry, user, clusters, wanted)


@router.get("/inventory", dependencies=[Turn], response_model=inventory.Inventory)
async def fleet_inventory(
    registry: Annotated[ClusterRegistry, Depends(get_registry)],
    user: CurrentUser,
    session: Session,
    fresh: bool = False,
) -> inventory.Inventory:
    """Version, nodes, where it runs and add-ons of every cluster in the caller's projects.
    Nodes and add-ons are cluster-wide: they need access to the whole cluster."""
    fresh = _fresh(user.user_id, fresh)
    clusters = await fleet_clusters.readable(registry, user, session)

    async def probe(cluster: fleet_clusters.FleetCluster) -> ClusterStatus:
        try:
            return await registry.check(cluster.id)
        except Exception as exc:
            return ClusterStatus(reachable=False, error=describe_error(exc))

    statuses = dict(
        zip([c.id for c in clusters], await asyncio.gather(*map(probe, clusters)), strict=True)
    )
    rows: dict[str, inventory.ClusterInventory] = {}
    to_read = []
    for cluster in clusters:
        status = statuses[cluster.id]
        known = None if fresh else inventory.cached(cluster.id)
        if not user.access.can("read", cluster.id, None):
            rows[cluster.id] = inventory.for_member(cluster, status)
        elif not status.reachable or status.can_read is False:
            reason = status.error or "Cluster unreachable"
            rows[cluster.id] = inventory.unreachable(cluster, reason, status.version)
        elif known:
            rows[cluster.id] = known.model_copy(update={"name": cluster.name})
        else:
            to_read.append(cluster)

    def work(
        cluster: fleet_clusters.FleetCluster, api: ApiClient, deadline: fleet_clusters.Deadline
    ) -> inventory.ClusterInventory:
        return inventory.read_cluster(cluster, api, statuses[cluster.id], deadline)

    def failed(cluster: fleet_clusters.FleetCluster, error: str) -> inventory.ClusterInventory:
        return inventory.unreachable(cluster, error, statuses[cluster.id].version)

    read = await fleet_clusters.ask_each(registry, to_read, inventory.CLUSTER_SECONDS, work, failed)
    rows.update({row.cluster_id: row for row in read})
    return inventory.Inventory(slots=inventory.SLOTS, clusters=[rows[c.id] for c in clusters])


@router.get("/compare", dependencies=[Turn], response_model=compare.Comparison)
async def fleet_compare(
    registry: Annotated[ClusterRegistry, Depends(get_registry)],
    user: CurrentUser,
    session: Session,
    left: Annotated[str, Query(min_length=1)],
    right: Annotated[str, Query(min_length=1)],
    namespace: Annotated[str, Query(min_length=1, max_length=63)],
    right_namespace: Annotated[str | None, Query(max_length=63)] = None,
    kind: Annotated[str | None, Query(max_length=64)] = None,
    name: Annotated[str | None, Query(max_length=253)] = None,
) -> compare.Comparison:
    """How a namespace differs between two clusters, or with ``kind`` and ``name`` one workload
    and the ConfigMaps and Secrets it reads. Secrets by name only; values that may be secret are
    compared and not shown."""
    here = _namespace(namespace)
    if here is None:
        raise HTTPException(status_code=422, detail="Pick a namespace to compare")
    there = _namespace(right_namespace) or here
    check(user, "read", left, here)
    check(user, "read", right, there)
    if (left, here) == (right, there):
        raise HTTPException(status_code=422, detail="Pick two clusters, or two namespaces")
    if bool(kind) != bool(name):
        raise HTTPException(status_code=422, detail="A workload needs both its kind and its name")
    try:
        workload = compare.workload_kind(kind) if kind else None
        if name:
            resource_path("", "v1", "pods", here, name)
    except ValueError as exc:  # also an invalid name
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    try:
        sides = [await fleet_clusters.named(registry, session, cid) for cid in (left, right)]
    except ClusterNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    def read() -> tuple[compare.Loaded, compare.Loaded]:
        apis = []
        for side in sides:
            try:
                apis.append(registry.api_client(side.id))
            except Exception as exc:
                raise compare.CompareError(f"{side.name}: {describe_error(exc)}") from exc
        pair, spaces = (apis[0], apis[1]), (here, there)
        if workload and name:
            return compare.read_workloads(pair, spaces, workload, name)
        return compare.read_namespaces(pair, spaces)

    try:
        loaded = await fleet_clusters.in_thread(read)
    except compare.CompareError as exc:
        raise HTTPException(status_code=502, detail=f"Could not compare. {exc}") from exc
    objects, notes = compare.compare(*loaded, (sides[0].name, sides[1].name))
    return compare.summarize(
        compare.Side(cluster_id=left, cluster_name=sides[0].name, namespace=here),
        compare.Side(cluster_id=right, cluster_name=sides[1].name, namespace=there),
        objects,
        notes,
    )
