"""The clusters a fleet question is asked of, and how each one is asked: in a thread, with a
time limit, so that one slow or broken cluster never holds up the others."""

import asyncio
import time
from collections.abc import Callable
from dataclasses import dataclass

from kubernetes.client import ApiClient
from sqlalchemy.ext.asyncio import AsyncSession

from kubeiq.auth import membership
from kubeiq.auth.deps import Principal
from kubeiq.clusters import meta
from kubeiq.clusters.base import ClusterInfo
from kubeiq.clusters.errors import describe_error
from kubeiq.clusters.registry import ClusterRegistry, needs_login

# (connect, read) seconds for one request. Shorter than the collectors': a fleet page waits for
# every cluster, and a list that needs longer than this is reported, not waited for.
REQUEST_TIMEOUT = (3.0, 8.0)
AT_ONCE = 8  # clusters asked at the same time
SLOW = "Did not answer in time"


@dataclass(frozen=True)
class FleetCluster:
    id: str
    name: str  # the display name when an admin set one
    info: ClusterInfo


async def readable(
    registry: ClusterRegistry, user: Principal, session: AsyncSession
) -> list[FleetCluster]:
    """The clusters in the caller's projects, as the cluster list shows them (hidden ones not)."""
    allowed = user.access.clusters()
    hidden = await membership.hidden(session)
    rows = await meta.all_rows(session)
    return [
        FleetCluster(c.id, meta.to_meta(rows.get(c.id)).display_name or c.name, c)
        for c in registry.list_clusters()
        if (allowed is None or c.id in allowed) and c.id not in hidden
    ]


async def named(registry: ClusterRegistry, session: AsyncSession, cluster_id: str) -> FleetCluster:
    """One cluster with the name people know it by. Raises ``ClusterNotFoundError``."""
    info = registry.get_cluster(cluster_id)
    settings = await meta.get(session, cluster_id)
    return FleetCluster(info.id, settings.display_name or info.name, info)


class Deadline:
    """When the answer of one cluster is due."""

    def __init__(self, seconds: float) -> None:
        self.at = time.monotonic() + seconds

    @property
    def left(self) -> float:
        return max(0.0, self.at - time.monotonic())

    @property
    def passed(self) -> bool:
        return time.monotonic() >= self.at


async def ask_each[T](
    registry: ClusterRegistry,
    clusters: list[FleetCluster],
    seconds: float,
    work: Callable[[FleetCluster, ApiClient, Deadline], T],
    failed: Callable[[FleetCluster, str], T],
) -> list[T]:
    """``work`` for every cluster, in threads, a few at a time. ``failed`` makes the answer of a
    cluster that has no client, raised or ran out of time: the others are not affected."""
    gate = asyncio.Semaphore(AT_ONCE)

    def one(cluster: FleetCluster, deadline: Deadline) -> T:
        if cluster.info.login:
            return failed(cluster, needs_login(cluster.info.login))
        try:
            api = registry.api_client(cluster.id)  # a cloud cluster fetches its token here
            return work(cluster, api, deadline)
        except Exception as exc:
            return failed(cluster, describe_error(exc))

    async def guarded(cluster: FleetCluster) -> T:
        async with gate:
            try:
                # ``work`` watches the deadline itself; the extra seconds are for a request that
                # was already on its way when time ran out.
                call = asyncio.to_thread(one, cluster, Deadline(seconds))
                return await asyncio.wait_for(call, seconds + sum(REQUEST_TIMEOUT))
            except TimeoutError:
                return failed(cluster, SLOW)

    return list(await asyncio.gather(*(guarded(c) for c in clusters)))
