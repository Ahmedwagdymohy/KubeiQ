"""What each day cost, added up from the samples KubeiQ took that day."""

from datetime import UTC, datetime, timedelta

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from kubeiq.db.models import DEFAULT_ORG, CostDaily
from kubeiq.products.cost.allocate import Priced
from kubeiq.products.cost.models import Point

KEEP_DAYS = 400
TOTAL = "*"
IDLE = "*idle"
DAY_HOURS = 24.0


def spent(priced: Priced) -> dict[str, float]:
    """Per hour: the whole cluster, what is idle, and each namespace."""
    found: dict[str, float] = {TOTAL: priced.total, IDLE: priced.idle}
    for pod in priced.pods:
        found[pod.namespace] = found.get(pod.namespace, 0) + pod.cost
    for claim in priced.claims:
        found[claim.namespace] = found.get(claim.namespace, 0) + claim.cost
    for lb in priced.balancers:
        found[lb.namespace] = found.get(lb.namespace, 0) + lb.cost
    return found


async def record(
    session: AsyncSession,
    cluster_id: str,
    priced: Priced,
    hours: float,
    now: datetime | None = None,
) -> None:
    """Add ``hours`` at the present rates to today."""
    if hours <= 0:
        return
    day = (now or datetime.now(UTC)).astimezone(UTC).date().isoformat()
    rows = (
        await session.scalars(
            select(CostDaily).where(
                CostDaily.org_id == DEFAULT_ORG,
                CostDaily.cluster_id == cluster_id,
                CostDaily.day == day,
            )
        )
    ).all()
    existing = {row.scope: row for row in rows}
    for scope, hourly in spent(priced).items():
        row = existing.get(scope[:253])
        if row is None:
            row = CostDaily(cluster_id=cluster_id, day=day, scope=scope[:253], cost=0, hours=0)
            session.add(row)
        elif row.currency != priced.currency:
            # The price sheet changed currency today. Two currencies are never added up: the
            # day starts again in the new one, and counts for less than it was.
            row.cost, row.hours = 0, 0
        # A day has 24 hours, whoever sampled it and however often.
        add = min(hours, DAY_HOURS - row.hours)
        row.currency = priced.currency
        if add <= 0:
            continue
        row.cost += hourly * add
        row.hours += add
    await session.commit()


async def points(
    session: AsyncSession,
    cluster_id: str,
    days: int,
    namespaces: set[str] | None,
    currency: str | None = None,
) -> list[Point]:
    """One point a day. ``namespaces``: what the reader may see; None is the whole cluster.
    ``currency``: days recorded in another one are left out, not shown as if they were this."""
    since = (datetime.now(UTC) - timedelta(days=days)).date().isoformat()
    query = select(CostDaily).where(
        CostDaily.org_id == DEFAULT_ORG, CostDaily.cluster_id == cluster_id, CostDaily.day >= since
    )
    if currency is not None:
        query = query.where(CostDaily.currency == currency)
    if namespaces is None:
        query = query.where(CostDaily.scope.in_([TOTAL, IDLE]))
    else:
        query = query.where(CostDaily.scope.in_(sorted(namespaces)))
    days_found: dict[str, Point] = {}
    for row in (await session.scalars(query.order_by(CostDaily.day))).all():
        point = days_found.setdefault(row.day, Point(day=row.day, cost=0, hours=0))
        if row.scope == IDLE:
            point.idle = row.cost
            continue
        point.cost += row.cost
        point.hours = max(point.hours, min(24.0, row.hours))
    return list(days_found.values())


async def of_scope(
    session: AsyncSession, cluster_id: str, scope: str, days: int, now: datetime | None = None
) -> list[tuple[str, float, float]]:
    """(day, cost, hours) of one namespace or of the whole cluster, oldest first."""
    since = ((now or datetime.now(UTC)) - timedelta(days=days)).date().isoformat()
    rows = await session.execute(
        select(CostDaily.day, CostDaily.cost, CostDaily.hours)
        .where(
            CostDaily.org_id == DEFAULT_ORG,
            CostDaily.cluster_id == cluster_id,
            CostDaily.scope == scope,
            CostDaily.day >= since,
        )
        .order_by(CostDaily.day)
    )
    return [(day, float(cost), float(hours)) for day, cost, hours in rows.all()]


async def forget_old(session: AsyncSession, now: datetime | None = None) -> None:
    oldest = ((now or datetime.now(UTC)) - timedelta(days=KEEP_DAYS)).date().isoformat()
    await session.execute(delete(CostDaily).where(CostDaily.day < oldest))
    await session.commit()
