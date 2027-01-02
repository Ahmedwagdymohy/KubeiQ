"""The clusters a fleet question is asked of, and how each one is asked: in a thread, with a
time limit, so that one slow or broken cluster never holds up the others."""

import asyncio
import time
from collections.abc import AsyncIterator, Callable
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import asynccontextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field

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
# Fleet questions wait in threads of their own. The shared pool serves every other read of a
# cluster, and a few people asking the whole fleet at once must not keep those waiting.
THREADS = 16
PER_USER = 2  # questions of one person that run at the same time
WAITING = 6  # and how many more of theirs may wait for a turn
# Threads one person's questions hold together. Two questions ask eight clusters each, which is
# every thread there is: with this, it takes three people to fill them, not one.
THREADS_EACH = 6
BUSY = "Too many fleet questions at once. Wait for the ones that are running"
_pool = ThreadPoolExecutor(max_workers=THREADS, thread_name_prefix="fleet")


class BusyError(RuntimeError):
    pass


@dataclass
class _Line:
    user_id: str = ""
    gate: asyncio.Semaphore = field(default_factory=lambda: asyncio.Semaphore(PER_USER))
    threads: asyncio.Semaphore = field(default_factory=lambda: asyncio.Semaphore(THREADS_EACH))
    people: int = 0  # running and waiting
    working: int = 0  # threads at work for this person, also after their question gave up


_lines: dict[str, _Line] = {}
# Whose question this task is answering: set by ``turn``, read by ``in_thread``.
_asking: ContextVar[_Line | None] = ContextVar("fleet_asking", default=None)


def _forget(line: _Line) -> None:
    if not line.people and not line.working and _lines.get(line.user_id) is line:
        del _lines[line.user_id]


@asynccontextmanager
async def turn(user_id: str) -> AsyncIterator[None]:
    """One person's fleet questions run two at a time and a few more wait. Raises ``BusyError``
    past that, so nobody can fill the threads alone. Inside, ``in_thread`` counts against the
    person's own share of the threads."""
    line = _lines.setdefault(user_id, _Line(user_id))
    if line.people >= PER_USER + WAITING:
        raise BusyError(BUSY)
    line.people += 1
    before = _asking.get()
    try:
        async with line.gate:
            _asking.set(line)
            yield
    finally:
        _asking.set(before)
        line.people -= 1
        _forget(line)


async def in_thread[T](work: Callable[[], T]) -> T:
    """``work`` in one of the fleet's own threads. Within a ``turn`` at most ``THREADS_EACH``
    of one person's run at once; a place is given back when the thread really ends, not when
    the question stopped waiting for it."""
    loop = asyncio.get_running_loop()
    line = _asking.get()
    if line is None:
        return await loop.run_in_executor(_pool, work)
    await line.threads.acquire()
    line.working += 1

    def free() -> None:
        line.working -= 1
        line.threads.release()
        _forget(line)

    def ended(_: Future[T]) -> None:
        try:
            loop.call_soon_threadsafe(free)
        except RuntimeError:  # the loop is gone, and its lines with it
            pass

    try:
        running = _pool.submit(work)
    except BaseException:
        free()
        raise
    running.add_done_callback(ended)
    return await asyncio.wrap_future(running)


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
                deadline = Deadline(seconds)  # counts from now: a wait for a thread is part of it
                call = in_thread(lambda: one(cluster, deadline))
                return await asyncio.wait_for(call, seconds + sum(REQUEST_TIMEOUT))
            except TimeoutError:
                return failed(cluster, SLOW)

    return list(await asyncio.gather(*(guarded(c) for c in clusters)))
