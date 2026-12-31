"""How much workloads used over time (ADR 0060).

``UsageHistory`` is the one question right-sizing asks: what did each container of each workload
use over the last days. Today the answer comes from what Cluster Cost records itself, a sample
from metrics-server every few minutes kept as one row an hour for 30 days. A Prometheus-compatible
source can answer the same question later: add a provider, nothing else changes.
"""

import hashlib
from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Protocol

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from kubeiq.db.models import DEFAULT_ORG, CostUsage
from kubeiq.products.cost.allocate import Priced
from kubeiq.usage import history as cluster_history

KEEP = timedelta(days=30)
MAX_DAYS = 30
Series = tuple[str, str, str, str]  # namespace, kind, name, container


@dataclass(frozen=True)
class ContainerUsage:
    """What one container of a workload used in a window. CPU in cores, memory in bytes.

    ``cpu_p95`` is the 95th percentile of the hourly peaks of the busiest pod: higher than a
    percentile of every sample, on purpose. ``memory_peak`` is the most any pod held.
    """

    hours: int  # hours with a measurement
    samples: int
    first: datetime
    last: datetime
    cpu_p95: float
    cpu_peak: float
    cpu_mean: float
    memory_peak: float
    memory_mean: float


class UsageHistory(Protocol):
    name: str  # shown with the recommendation: where the numbers come from

    async def containers(
        self, session: AsyncSession, cluster_id: str, days: int
    ) -> dict[Series, ContainerUsage]:
        """Every container that was measured in the last ``days`` days."""
        ...

    async def cluster(
        self, session: AsyncSession, cluster_id: str, hours: int
    ) -> list[cluster_history.UsagePoint]:
        """The whole cluster's use over time, as a share of what its nodes offer."""
        ...


def series_id(series: Series) -> str:
    return hashlib.sha1("\x00".join(series).encode(), usedforsecurity=False).hexdigest()


def percentile(values: list[float], q: float) -> float:
    """Nearest-rank percentile: a value that was really measured."""
    if not values:
        return 0.0
    ordered = sorted(values)
    rank = max(1, -(-len(ordered) * q // 100))  # ceil
    return ordered[int(rank) - 1]


def _utc(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value


class Recorded:
    """KubeiQ's own measurements: the cluster samples of ADR 0015 and Cluster Cost's rows."""

    name = "KubeiQ's own measurements"

    async def containers(
        self, session: AsyncSession, cluster_id: str, days: int
    ) -> dict[Series, ContainerUsage]:
        since = datetime.now(UTC) - timedelta(days=min(days, MAX_DAYS))
        rows = await session.execute(
            select(
                CostUsage.namespace,
                CostUsage.kind,
                CostUsage.name,
                CostUsage.container,
                CostUsage.hour,
                CostUsage.samples,
                CostUsage.cpu_sum,
                CostUsage.cpu_max,
                CostUsage.memory_sum,
                CostUsage.memory_max,
            ).where(
                CostUsage.org_id == DEFAULT_ORG,
                CostUsage.cluster_id == cluster_id,
                CostUsage.hour >= since,
            )
        )
        grouped: dict[Series, list[tuple[datetime, int, float, float, float, float]]] = defaultdict(
            list
        )
        for ns, kind, name, container, hour, samples, cs, cm, ms, mm in rows.all():
            if samples:
                grouped[(ns, kind, name, container)].append((_utc(hour), samples, cs, cm, ms, mm))
        found = {}
        for key, hours in grouped.items():
            samples = sum(h[1] for h in hours)
            peaks = [h[3] for h in hours]
            found[key] = ContainerUsage(
                hours=len(hours),
                samples=samples,
                first=min(h[0] for h in hours),
                last=max(h[0] for h in hours),
                cpu_p95=percentile(peaks, 95),
                cpu_peak=max(peaks),
                cpu_mean=sum(h[2] for h in hours) / samples,
                memory_peak=max(h[5] for h in hours),
                memory_mean=sum(h[4] for h in hours) / samples,
            )
        return found

    async def cluster(
        self, session: AsyncSession, cluster_id: str, hours: int
    ) -> list[cluster_history.UsagePoint]:
        return await cluster_history.points(session, cluster_id, hours)


# In order: the first that knows the cluster answers. Prometheus goes in front when it exists.
PROVIDERS: list[UsageHistory] = [Recorded()]


async def containers(
    session: AsyncSession, cluster_id: str, days: int
) -> tuple[dict[Series, ContainerUsage], str]:
    for provider in PROVIDERS:
        found = await provider.containers(session, cluster_id, days)
        if found:
            return found, provider.name
    return {}, PROVIDERS[-1].name


def measure(priced: Priced) -> dict[Series, tuple[float, float, float, float]]:
    """One sample per container of each workload: (busiest pod's CPU, mean CPU, busiest pod's
    memory, mean memory) over the workload's pods that were measured."""
    seen: dict[Series, list[tuple[float, float]]] = defaultdict(list)
    for pod in priced.pods:
        for c in pod.containers:
            if c.cpu_usage is not None and c.memory_usage is not None:
                w = pod.workload
                seen[(w.namespace, w.kind, w.name, c.name)].append((c.cpu_usage, c.memory_usage))
    return {
        key: (
            max(v[0] for v in values),
            sum(v[0] for v in values) / len(values),
            max(v[1] for v in values),
            sum(v[1] for v in values) / len(values),
        )
        for key, values in seen.items()
    }


async def record(
    session: AsyncSession, cluster_id: str, priced: Priced, now: datetime | None = None
) -> int:
    """Add one sample to this hour's rows. Returns how many containers were measured."""
    if not priced.metrics:
        return 0
    now = now or datetime.now(UTC)
    hour = now.replace(minute=0, second=0, microsecond=0)
    sample = measure(priced)
    rows = (
        await session.scalars(
            select(CostUsage).where(
                CostUsage.org_id == DEFAULT_ORG,
                CostUsage.cluster_id == cluster_id,
                CostUsage.hour == hour,
            )
        )
    ).all()
    existing = {row.series: row for row in rows}
    for key, (cpu_max, cpu_mean, memory_max, memory_mean) in sample.items():
        sid = series_id(key)
        row = existing.get(sid)
        if row is None:
            row = CostUsage(
                cluster_id=cluster_id,
                series=sid,
                namespace=key[0][:253],
                kind=key[1][:64],
                name=key[2][:253],
                container=key[3][:253],
                hour=hour,
                samples=0,
                cpu_sum=0,
                cpu_max=0,
                memory_sum=0,
                memory_max=0,
            )
            session.add(row)
        row.samples += 1
        row.cpu_sum += cpu_mean
        row.cpu_max = max(row.cpu_max, cpu_max)
        row.memory_sum += memory_mean
        row.memory_max = max(row.memory_max, memory_max)
    await session.commit()
    return len(sample)


async def forget_old(session: AsyncSession, now: datetime | None = None) -> None:
    now = now or datetime.now(UTC)
    await session.execute(delete(CostUsage).where(CostUsage.hour < now - KEEP))
    await session.commit()
