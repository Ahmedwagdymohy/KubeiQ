"""Cluster Cost's working parts: reading and pricing a cluster (kept for a minute), the loop that
samples every cluster, and the fleet's totals."""

import asyncio
import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from loguru import logger
from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncSession

from kubeiq.auth import membership
from kubeiq.auth import repository as auth_repository
from kubeiq.clusters import meta
from kubeiq.clusters.errors import describe_error
from kubeiq.clusters.registry import ClusterRegistry
from kubeiq.db.models import CostDaily, CostUsage
from kubeiq.db.session import get_sessionmaker
from kubeiq.products.cost import collect, prices, trend, usage
from kubeiq.products.cost.allocate import Priced
from kubeiq.products.cost.allocate import price as price_snapshot
from kubeiq.products.cost.models import ClusterTotal, Fleet, RowBasis
from kubeiq.products.cost.prices import HOURS_PER_MONTH, PriceSheet, PriceTable

FRESH_SECONDS = 60.0
READ_TIMEOUT = 45.0
FLEET_TIMEOUT = 20.0
_AT_ONCE = 4


@dataclass
class Seen:
    priced: Priced
    table: PriceTable
    sheet: PriceSheet
    at: float  # monotonic

    @property
    def storage_basis(self) -> RowBasis:
        return "custom" if self.sheet.mode == "custom" else "generic"


_cache: dict[str, Seen] = {}
_locks: dict[str, asyncio.Lock] = {}
_last_sample: dict[str, float] = {}


def forget_cache() -> None:
    """Prices changed, or a test starts: nothing read earlier is used again."""
    _cache.clear()
    _last_sample.clear()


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
        seen = Seen(price_snapshot(snapshot, table, sheet), table, sheet, time.monotonic())
        _cache[cluster_id] = seen
        return seen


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


async def sample_once(registry: ClusterRegistry, interval: float) -> int:
    """Read every cluster once: its usage goes into this hour, its cost into today."""
    async with get_sessionmaker()() as session:
        ids = await sampled_clusters(session, registry)
    gate = asyncio.Semaphore(_AT_ONCE)
    done = 0

    async def one(cluster_id: str) -> None:
        nonlocal done
        async with gate, get_sessionmaker()() as session:
            try:
                seen = await see(session, registry, cluster_id, fresh=True)
            except Exception as exc:
                logger.debug("Cost sample failed for {}: {}", cluster_id, describe_error(exc))
                return
            now = time.monotonic()
            last = _last_sample.get(cluster_id)
            # A gap (KubeiQ was off, the cluster did not answer) is not filled in.
            hours = min(now - last, 2 * interval) / 3600 if last else interval / 3600
            _last_sample[cluster_id] = now
            await usage.record(session, cluster_id, seen.priced)
            await trend.record(session, cluster_id, seen.priced, hours)
            done += 1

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
    """These clusters were removed: what was measured and added up for them goes too."""
    for model in (CostUsage, CostDaily):
        await session.execute(
            delete(model)
            .where(model.cluster_id.in_(cluster_ids))
            .execution_options(synchronize_session=False)
        )
    await session.commit()
    for cluster_id in cluster_ids:
        _cache.pop(cluster_id, None)
        _last_sample.pop(cluster_id, None)
