"""Cluster Cost's working parts: reading and pricing a cluster (kept for a minute), the loop that
samples every cluster, and the fleet's totals."""

import asyncio
import time
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from loguru import logger
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from kubeiq.auth import membership
from kubeiq.auth import repository as auth_repository
from kubeiq.clusters import meta
from kubeiq.clusters.errors import describe_error
from kubeiq.clusters.registry import ClusterRegistry
from kubeiq.core.config import get_settings
from kubeiq.db.models import (
    DEFAULT_ORG,
    CostBudget,
    CostChange,
    CostDaily,
    CostSleep,
    CostUsage,
    WatchIncident,
)
from kubeiq.db.session import get_sessionmaker
from kubeiq.products.cost import (
    advisor,
    budgets,
    collect,
    gpu,
    lease,
    opencost,
    prices,
    rightsize,
    sources,
    trend,
    usage,
    waste,
)
from kubeiq.products.cost.allocate import Priced
from kubeiq.products.cost.allocate import price as price_snapshot
from kubeiq.products.cost.models import ClusterTotal, Fleet, RowBasis
from kubeiq.products.cost.prices import HOURS_PER_MONTH, PriceSheet, PriceTable

FRESH_SECONDS = 60.0
HISTORY_SECONDS = 300.0
OOM_DAYS = 14
READ_TIMEOUT = 45.0
FLEET_TIMEOUT = 20.0
_AT_ONCE = 4


@dataclass
class Seen:
    priced: Priced
    table: PriceTable
    sheet: PriceSheet
    at: float  # monotonic
    open_cost: opencost.Status = field(default_factory=opencost.Status)

    @property
    def storage_basis(self) -> RowBasis:
        return self.priced.storage_basis


@dataclass
class Sized:
    """Right-sizing and waste of one cluster, worked out from one reading of it."""

    recommendations: list[rightsize.Recommendation]
    findings: list[waste.Finding]
    hours: int  # the longest history behind them
    source: str
    of: float  # the reading it was worked out from


_cache: dict[str, Seen] = {}
_sized: dict[tuple[str, int], Sized] = {}
_history: dict[tuple[str, int], tuple[float, dict[usage.Series, usage.ContainerUsage], str]] = {}
_locks: dict[str, asyncio.Lock] = {}
# Per cluster: when GPU use was last read. A longer silence starts every quiet row again.
_quiet_read: dict[str, datetime] = {}
QUIET_GAP = timedelta(minutes=15)
_gpus: dict[str, tuple[float, gpu.GpuReport]] = {}
_advice: dict[str, tuple[float, advisor.Autoscaling]] = {}
# Per cluster: since when each GPU pod's every reading was under the idle line (gpu.py).
_quiet: dict[str, dict[tuple[str, str], datetime]] = {}


MAX_CACHED = 64  # clusters each cache remembers; the one read longest ago goes first


def _keep(cache: dict[Any, Any], key: Any, value: Any) -> None:
    """Remember ``value``, and forget the oldest entries beyond ``MAX_CACHED``."""
    cache.pop(key, None)
    cache[key] = value
    while len(cache) > MAX_CACHED:
        del cache[next(iter(cache))]


def _sample_interval() -> timedelta:
    return timedelta(seconds=max(get_settings().cost_sample_seconds, 0))


def forget_cluster(cluster_id: str) -> None:
    """Something changed in this cluster just now: read it again for the next page."""
    _cache.pop(cluster_id, None)
    _gpus.pop(cluster_id, None)
    _advice.pop(cluster_id, None)
    for key in [k for k in _sized if k[0] == cluster_id]:
        del _sized[key]


def forget_cache() -> None:
    """Prices changed, or a test starts: nothing read earlier is used again."""
    _quiet.clear()
    _cache.clear()
    _sized.clear()
    _history.clear()
    _quiet_read.clear()
    _gpus.clear()
    _advice.clear()


async def see(
    session: AsyncSession, registry: ClusterRegistry, cluster_id: str, fresh: bool = False
) -> Seen:
    """The cluster, read and priced. One read serves everyone for a minute."""
    found = _cache.get(cluster_id)
    if found and not fresh and time.monotonic() - found.at < FRESH_SECONDS:
        return found
    lock = _locks.setdefault(cluster_id, asyncio.Lock())
    async with lock:
        found = _cache.get(cluster_id)
        if found and not fresh and time.monotonic() - found.at < FRESH_SECONDS:
            return found
        api = registry.api_client(cluster_id)
        table, sheet = await prices.table(session), await prices.sheet(session)
        snapshot = await asyncio.wait_for(asyncio.to_thread(collect.snapshot, api), READ_TIMEOUT)
        use = sheet.opencost and sheet.mode != "custom"
        confirmed = (await sources.of(session, cluster_id)).opencost
        status, known = await asyncio.wait_for(
            asyncio.to_thread(opencost.read, api, snapshot.of("services"), confirmed, use),
            READ_TIMEOUT,
        )
        priced = price_snapshot(snapshot, table, sheet, known)
        seen = Seen(priced, table, sheet, time.monotonic(), status)
        _keep(_cache, cluster_id, seen)
        return seen


async def _oom(session: AsyncSession, cluster_id: str) -> dict[str, datetime]:
    """Workloads the rules saw killed for memory lately: "namespace/kind/name" -> when."""
    since = datetime.now(UTC) - timedelta(days=OOM_DAYS)
    rows = await session.execute(
        select(WatchIncident.workload, WatchIncident.last_seen).where(
            WatchIncident.org_id == DEFAULT_ORG,
            WatchIncident.cluster_id == cluster_id,
            WatchIncident.type.ilike("%OOM%"),
            WatchIncident.last_seen >= since,
        )
    )
    found: dict[str, datetime] = {}
    for workload, seen_at in rows.all():
        parts = str(workload).split("/")  # "Deployment/shop/web"
        if len(parts) == 3:
            key = f"{parts[1]}/{parts[0]}/{parts[2]}"
            at = seen_at.replace(tzinfo=UTC) if seen_at.tzinfo is None else seen_at
            found[key] = max(found.get(key, at), at)
    return found


async def size(
    session: AsyncSession, registry: ClusterRegistry, cluster_id: str, days: int = 14
) -> tuple[Seen, Sized]:
    """The cluster with its recommendations and waste. The history is asked for every five
    minutes at most; the rules run again whenever the cluster was read again."""
    seen = await see(session, registry, cluster_id)
    done = _sized.get((cluster_id, days))
    if done and done.of == seen.at:
        return seen, done
    kept = _history.get((cluster_id, days))
    if kept is None or time.monotonic() - kept[0] > HISTORY_SECONDS:
        found, source = await usage.containers(session, cluster_id, days)
        kept = (time.monotonic(), found, source)
        _keep(_history, (cluster_id, days), kept)
    _, history, source = kept
    signals = rightsize.Signals(
        oom=await _oom(session, cluster_id), scaled=rightsize.autoscaled(seen.priced)
    )
    recommendations = rightsize.recommend(seen.priced, history, source, signals)
    schedules = (
        await session.execute(
            select(CostSleep.namespace, CostSleep.held, CostSleep.enabled, CostSleep.state).where(
                CostSleep.org_id == DEFAULT_ORG, CostSleep.cluster_id == cluster_id
            )
        )
    ).all()
    held = {(namespace, h["kind"], h["name"]) for namespace, rows, _, _ in schedules for h in rows}
    # A namespace with a schedule that is on, or that still sleeps: what is at zero there, and
    # what that needs when it wakes, is not waste.
    asleep = frozenset(
        namespace for namespace, rows, on, state in schedules if on or rows or state != "awake"
    )
    findings = waste.detect(
        seen.priced,
        history,
        recommendations,
        lambda *key: tuple(key) in held,
        sleeping_namespaces=asleep,
    )
    sized = Sized(
        recommendations=recommendations,
        findings=findings,
        hours=max((h.hours for h in history.values()), default=0),
        source=source,
        of=seen.at,
    )
    _keep(_sized, (cluster_id, days), sized)
    return seen, sized


async def gpus(session: AsyncSession, registry: ClusterRegistry, cluster_id: str) -> gpu.GpuReport:
    """GPUs and who holds them. The exporter and the queue are asked once per reading of the
    cluster, and only when the cluster has GPUs at all."""
    seen = await see(session, registry, cluster_id)
    done = _gpus.get(cluster_id)
    if done and done[0] == seen.at:
        return done[1]
    status = gpu.Dcgm()
    readings: dict[tuple[str, str], gpu.Reading] = {}
    queued: tuple[bool, list[gpu.Waiting]] = (False, [])
    if any(n.gpus > 0 for n in seen.priced.nodes) or any(p.gpus > 0 for p in seen.priced.pods):
        api = registry.api_client(cluster_id)
        confirmed = (await sources.of(session, cluster_id)).dcgm_namespace
        status, readings = await asyncio.wait_for(
            asyncio.to_thread(gpu.read_dcgm, api, seen.priced, confirmed), READ_TIMEOUT
        )
        queued = await asyncio.wait_for(asyncio.to_thread(gpu.read_kueue, api), READ_TIMEOUT)
    # A pod is quiet since the first of an unbroken row of low readings. The sampler reads the
    # exporter every few minutes, so "idle" rests on many readings and never on one.
    now = datetime.now(UTC)
    quiet = _quiet.get(cluster_id, {})
    # Readings come from the sampler, or with sampling off only when somebody opens the page.
    # Two readings far apart say nothing about the time between them: the row starts again.
    last_read = _quiet_read.get(cluster_id)
    if last_read is None or now - last_read > max(QUIET_GAP, 2 * _sample_interval()):
        quiet = {}
    _keep(_quiet_read, cluster_id, now)
    quiet = {
        key: quiet.get(key, now) for key, r in readings.items() if r.percent < gpu.IDLE_PERCENT
    }
    _keep(_quiet, cluster_id, quiet)
    found = gpu.report(cluster_id, seen.priced, status, readings, queued, quiet_since=quiet)
    _keep(_gpus, cluster_id, (seen.at, found))
    return found


async def autoscaling(
    session: AsyncSession, registry: ClusterRegistry, cluster_id: str
) -> advisor.Autoscaling:
    seen = await see(session, registry, cluster_id)
    done = _advice.get(cluster_id)
    if done and done[0] == seen.at:
        return done[1]
    extra = await asyncio.wait_for(
        asyncio.to_thread(advisor.read_extra, registry.api_client(cluster_id)), READ_TIMEOUT
    )
    found = advisor.advise(cluster_id, seen.priced, extra)
    _keep(_advice, cluster_id, (seen.at, found))
    return found


async def sampled_clusters(session: AsyncSession, registry: ClusterRegistry) -> list[str]:
    """Clusters in a project that are not hidden, can be reached and have metrics on."""
    wanted = await auth_repository.project_clusters(session)
    hidden = await membership.hidden(session)
    settings = await meta.all_rows(session)
    return [
        c.id
        for c in registry.list_clusters()
        if c.id in wanted and c.id not in hidden and not c.login
        if settings.get(c.id) is None or settings[c.id].metrics
    ]


async def _alerts(
    session: AsyncSession, registry: ClusterRegistry, cluster_id: str, name: str, seen: Seen
) -> None:
    """Budgets, anomalies and the weekly digest of one cluster (ADR 0064)."""
    possible = None
    now = datetime.now(UTC)
    week = budgets.digest_due(await budgets.settings(session), now)
    # The digest wants the waste, which is the expensive part: only worked out for a digest
    # that is still to be written, once a week and not at every sample.
    if week and await budgets.digest_wanted(session, cluster_id, week, seen.priced.currency, now):
        _, sized = await size(session, registry, cluster_id)
        possible = sum(f.monthly for f in sized.findings)
    await budgets.check(session, cluster_id, name, seen.priced, possible)


async def sample_once(registry: ClusterRegistry, interval: float) -> int:
    """Read every cluster once: its usage goes into this hour, its cost into today."""
    async with get_sessionmaker()() as session:
        ids = await sampled_clusters(session, registry)
    gate = asyncio.Semaphore(_AT_ONCE)
    names = {c.id: c.name for c in registry.list_clusters()}
    done = 0

    async def one(cluster_id: str) -> None:
        nonlocal done
        async with gate, get_sessionmaker()() as session:
            # One sample of a cluster per interval, whichever copy of KubeiQ takes it: the
            # claim is a row in the database, so two copies cannot both count the same minutes.
            if not await lease.take(f"sample:{cluster_id}", 0.8 * interval, uuid.uuid4().hex):
                return
            try:
                seen = await see(session, registry, cluster_id, fresh=True)
            except Exception as exc:
                logger.debug("Cost sample failed for {}: {}", cluster_id, describe_error(exc))
                return
            # The time since the last sample by any copy of KubeiQ, from the database: two
            # copies taking turns must not each count the time back to their own last sample.
            # A gap (KubeiQ was off, the cluster did not answer) is not filled in.
            gap = await lease.since(f"sampled:{cluster_id}")
            hours = (interval if gap is None else min(gap, 2 * interval)) / 3600
            await usage.record(session, cluster_id, seen.priced)
            await trend.record(session, cluster_id, seen.priced, hours)
            done += 1
            if any(n.gpus > 0 for n in seen.priced.nodes):
                try:
                    await gpus(session, registry, cluster_id)  # one more reading of GPU use
                except Exception as exc:
                    logger.debug("GPU reading failed for {}: {}", cluster_id, describe_error(exc))
            try:
                await _alerts(
                    session, registry, cluster_id, names.get(cluster_id, cluster_id), seen
                )
            except Exception:
                logger.exception("Cost alerts failed for {}", cluster_id)

    await asyncio.gather(*(one(cid) for cid in ids))
    return done


async def sample_forever(registry: ClusterRegistry, interval: float) -> None:
    last_cleanup = datetime.now(UTC) - timedelta(days=1)
    while True:
        try:
            await sample_once(registry, interval)
            if datetime.now(UTC) - last_cleanup > timedelta(hours=6):
                async with get_sessionmaker()() as session:
                    await usage.forget_old(session)
                    await trend.forget_old(session)
                last_cleanup = datetime.now(UTC)
        except Exception:
            logger.exception("Cost sampling failed")
        await asyncio.sleep(interval)


async def fleet(session: AsyncSession, registry: ClusterRegistry, cluster_ids: list[str]) -> Fleet:
    """One line per cluster. A cluster that does not answer has no number and says why."""
    names = {c.id: c.name for c in registry.list_clusters()}
    settings = await meta.all_rows(session)
    table, sheet = await prices.table(session), await prices.sheet(session)

    async def one(cluster_id: str) -> ClusterTotal:
        row = settings.get(cluster_id)
        name = (row.display_name if row else None) or names.get(cluster_id, cluster_id)
        try:
            async with get_sessionmaker()() as own:
                seen = await asyncio.wait_for(see(own, registry, cluster_id), FLEET_TIMEOUT)
        except TimeoutError:
            return ClusterTotal(cluster_id=cluster_id, name=name, error="It did not answer in time")
        except Exception as exc:
            return ClusterTotal(cluster_id=cluster_id, name=name, error=describe_error(exc))
        p = seen.priced
        bases = {n.rates.basis for n in p.nodes}
        return ClusterTotal(
            cluster_id=cluster_id,
            name=name,
            monthly=p.total * HOURS_PER_MONTH,
            idle_monthly=p.idle * HOURS_PER_MONTH,
            idle_share=p.idle / p.compute if p.compute else None,
            nodes=len(p.nodes),
            basis="mixed" if len(bases) > 1 else next(iter(bases), "generic"),
            source="opencost" if seen.open_cost.used else "kubeiq",
        )

    totals = list(await asyncio.gather(*(one(cid) for cid in cluster_ids)))
    totals.sort(key=lambda t: (-(t.monthly or 0), t.name))
    return Fleet(
        currency=sheet.currency,
        monthly=sum(t.monthly or 0 for t in totals),
        idle_monthly=sum(t.idle_monthly or 0 for t in totals),
        clusters=totals,
        prices_updated=table.updated,
    )


async def forget_clusters(session: AsyncSession, cluster_ids: set[str]) -> None:
    """These clusters were removed: what was measured and added up for them goes too.

    The platform has KubeiQ give back what it holds in a cluster before it removes one (see
    ``hold.py``). If something is still held here, a namespace at zero or a watched change, this
    is the last moment KubeiQ knows about it: the way to restore it by hand goes to the activity
    log and the server log before the record is deleted.
    """
    sleeping = (
        await session.scalars(
            select(CostSleep).where(
                CostSleep.org_id == DEFAULT_ORG, CostSleep.cluster_id.in_(cluster_ids)
            )
        )
    ).all()
    for row in sleeping:
        if not row.held:
            continue
        by_hand = "; ".join(
            f"kubectl -n {row.namespace} scale {h['kind'].lower()}/{h['name']} "
            f"--replicas={h['replicas']}"
            for h in row.held
        )
        logger.warning(
            "Cluster {} was removed while namespace {} was asleep. Wake it by hand: {}",
            row.cluster_id,
            row.namespace,
            by_hand,
        )
        await auth_repository.record(
            session,
            "KubeiQ",
            "cost.wake",
            target=f"namespace/{row.namespace}",
            cluster_id=row.cluster_id,
            namespace=row.namespace,
            detail=f"The cluster was removed while this namespace was asleep. KubeiQ can no "
            f"longer wake it. By hand: {by_hand}"[:2000],
            ok=False,
        )
    from kubeiq.products.cost import apply  # here: apply itself builds on this module

    watched = (
        await session.scalars(
            select(CostChange).where(
                CostChange.org_id == DEFAULT_ORG,
                CostChange.cluster_id.in_(cluster_ids),
                CostChange.status.in_(apply.WATCHED),
            )
        )
    ).all()
    for change in watched:
        by_hand = "; ".join(apply.undo_commands(change)) or "set the old values again"
        logger.warning(
            "Cluster {} was removed while a right-sizing change of {}/{} was still watched. "
            "KubeiQ no longer watches it. To put the old values back by hand: {}",
            change.cluster_id,
            change.namespace,
            change.name,
            by_hand,
        )
        await auth_repository.record(
            session,
            "KubeiQ",
            apply.WATCH,
            target=f"{change.kind.lower()}/{change.name}",
            cluster_id=change.cluster_id,
            namespace=change.namespace,
            detail=f"The cluster was removed while this change was still watched: "
            f"{change.summary}. KubeiQ no longer watches it or takes it back. By hand: "
            f"{by_hand}"[:2000],
            ok=False,
        )
    for model in (CostUsage, CostDaily, CostBudget, CostChange, CostSleep):
        await session.execute(
            delete(model)
            .where(model.cluster_id.in_(cluster_ids))
            .execution_options(synchronize_session=False)
        )
    await session.commit()
    await sources.forget(session, cluster_ids)
    for cluster_id in cluster_ids:
        forget_cluster(cluster_id)
        _quiet.pop(cluster_id, None)
        _quiet_read.pop(cluster_id, None)
        _locks.pop(cluster_id, None)
    for key in [k for k in _history if k[0] in cluster_ids]:
        _history.pop(key, None)
