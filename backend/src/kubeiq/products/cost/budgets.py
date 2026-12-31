"""Budgets, cost anomalies and the weekly digest (ADR 0064).

A budget is a monthly amount for a cluster or one namespace of it. Everything here is worked out
from what KubeiQ already records each day (``trend.py``) and what the cluster costs now. Messages
leave through the notification outbox, so quiet hours, channels and per-cluster routing are the
ones an admin already set up.
"""

import calendar
import uuid
from collections import defaultdict
from datetime import UTC, datetime, timedelta
from typing import Literal

from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from kubeiq.db.models import DEFAULT_ORG, AlertOutbox, CostBudget, CostDaily
from kubeiq.notifications import outbox
from kubeiq.notifications.models import Alert
from kubeiq.products.cost import trend
from kubeiq.products.cost.allocate import Priced
from kubeiq.settings import repository

KEY = "cost_alerts"
NEAR = 0.8  # of the budget spent: the first message
FULL_DAY = 20.0  # hours seen: a day that counts for an average
BASE_DAYS = 7
MIN_BASE_DAYS = 3
MAX_BUDGETS = 200
NEVER = timedelta(days=3650)

# "unknown": the budget is in another currency than the price sheet, so nothing can be compared.
State = Literal["ok", "near", "forecast", "over", "unknown"]
_SAID: dict[State, str] = {
    "near": "has used {share}% of its budget",
    "forecast": "is on course to go over its budget",
    "over": "is over its budget",
}


class BudgetIn(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    cluster_id: str = Field(min_length=1, max_length=512)
    namespace: str | None = Field(default=None, max_length=253)  # None: the whole cluster
    monthly: float = Field(gt=0, le=1_000_000_000)


class Budget(BudgetIn):
    id: str
    currency: str
    spent: float  # this month, as far as KubeiQ saw it
    forecast: float  # the month, if the rest of it costs what the cluster costs now
    run_rate: float  # a month at what it costs now
    seen_days: float  # days of this month KubeiQ saw
    elapsed_days: float  # days of this month that have passed
    month_days: int
    state: State
    sheet_currency: str | None = None  # set when it differs from the budget's


class AlertSettings(BaseModel):
    # A cluster or namespace costs this much more a day than its average of the last week.
    anomaly_percent: float = Field(default=30, ge=5, le=1000)
    anomaly_min_daily: float = Field(default=5, ge=0, le=1_000_000)
    digest_weekday: int = Field(default=0, ge=0, le=6)  # Monday
    digest_hour: int = Field(default=8, ge=0, le=23)  # UTC


class Anomaly(BaseModel):
    scope: str  # a namespace, or "*" for the whole cluster
    daily: float  # what its last full day cost
    usual: float  # the average day of the last week
    days: int  # days the average rests on

    @property
    def more(self) -> float:
        return self.daily / self.usual - 1 if self.usual > 0 else 0.0


async def settings(session: AsyncSession) -> AlertSettings:
    try:
        return AlertSettings.model_validate(await repository.get_value(session, KEY) or {})
    except ValueError:
        return AlertSettings()


async def save_settings(session: AsyncSession, value: AlertSettings) -> None:
    await repository.put_value(session, KEY, value.model_dump(mode="json"))


def measure(
    row: CostBudget,
    days: list[tuple[str, float, float]],
    hourly: float,
    now: datetime,
    currency: str | None = None,
) -> Budget:
    """Where a budget stands. ``days``: (day, cost, hours) of its scope; ``hourly``: what the
    scope costs now. Hours of this month KubeiQ did not see are estimated at the present rate, in
    the forecast only, never in what was spent. ``currency``: the price sheet's. A budget set in
    another one is not compared with anything: KubeiQ does not convert money."""
    month = now.strftime("%Y-%m")
    month_days = calendar.monthrange(now.year, now.month)[1]
    if currency is not None and currency != row.currency:
        return Budget(
            id=row.id,
            name=row.name,
            cluster_id=row.cluster_id,
            namespace=row.namespace,
            monthly=row.monthly,
            currency=row.currency,
            spent=0.0,
            forecast=0.0,
            run_rate=0.0,
            seen_days=0.0,
            elapsed_days=now.day - 1 + now.hour / 24,
            month_days=month_days,
            state="unknown",
            sheet_currency=currency,
        )
    mine = [(cost, hours) for day, cost, hours in days if day.startswith(month)]
    spent = sum(cost for cost, _ in mine)
    seen = min(sum(min(hours, 24.0) for _, hours in mine), month_days * 24.0)
    forecast = spent + hourly * (month_days * 24.0 - seen)
    state: State = "ok"
    if spent >= row.monthly:
        state = "over"
    elif forecast > row.monthly:
        state = "forecast"
    elif spent >= NEAR * row.monthly:
        state = "near"
    return Budget(
        id=row.id,
        name=row.name,
        cluster_id=row.cluster_id,
        namespace=row.namespace,
        monthly=row.monthly,
        currency=row.currency,
        spent=spent,
        forecast=forecast,
        run_rate=hourly * 730,
        seen_days=seen / 24,
        elapsed_days=now.day - 1 + now.hour / 24,
        month_days=month_days,
        state=state,
    )


async def history(
    session: AsyncSession, cluster_id: str, days: int, now: datetime, currency: str | None = None
) -> dict[str, list[tuple[str, float, float]]]:
    """Every scope of a cluster: its (day, cost, hours), oldest first. One query. Only days
    recorded in ``currency``."""
    since = (now - timedelta(days=days)).date().isoformat()
    rows = await session.execute(
        select(CostDaily.scope, CostDaily.day, CostDaily.cost, CostDaily.hours)
        .where(
            CostDaily.org_id == DEFAULT_ORG,
            CostDaily.cluster_id == cluster_id,
            CostDaily.day >= since,
            *([CostDaily.currency == currency] if currency is not None else []),
        )
        .order_by(CostDaily.day)
    )
    found: dict[str, list[tuple[str, float, float]]] = defaultdict(list)
    for scope, day, cost, hours in rows.all():
        found[scope].append((day, float(cost), float(hours)))
    return found


async def rows(session: AsyncSession, cluster_id: str | None = None) -> list[CostBudget]:
    query = select(CostBudget).where(CostBudget.org_id == DEFAULT_ORG)
    if cluster_id is not None:
        query = query.where(CostBudget.cluster_id == cluster_id)
    return list((await session.scalars(query.order_by(CostBudget.name))).all())


async def standing(
    session: AsyncSession, cluster_id: str, priced: Priced, now: datetime | None = None
) -> list[Budget]:
    """The budgets of a cluster and where each stands."""
    now = now or datetime.now(UTC)
    found = await rows(session, cluster_id)
    if not found:
        return []
    past = await history(session, cluster_id, 32, now, priced.currency)
    hourly = trend.spent(priced)
    return [
        measure(
            row,
            past.get(row.namespace or trend.TOTAL, []),
            hourly.get(row.namespace or trend.TOTAL, 0.0),
            now,
            priced.currency,
        )
        for row in found
    ]


async def create(session: AsyncSession, body: BudgetIn, currency: str, by: str) -> CostBudget:
    row = CostBudget(
        id=uuid.uuid4().hex[:12],
        cluster_id=body.cluster_id,
        namespace=body.namespace or None,
        name=body.name.strip(),
        monthly=body.monthly,
        currency=currency,
        created_by=by,
    )
    session.add(row)
    await session.commit()
    return row


def anomalies(
    past: dict[str, list[tuple[str, float, float]]],
    hourly: dict[str, float],
    rules: AlertSettings,
    now: datetime,
) -> list[Anomaly]:
    """Scopes whose last full day cost clearly more than their average day of the week before.
    The whole cluster first, then namespaces by how much money it is.

    A day is compared with days. What the scope costs this minute is not used: a batch job or a
    scale-up at the moment of the look is a peak, and a day's average would always lose to it.
    """
    today = now.date().isoformat()
    found = []
    for scope in hourly:
        if scope == trend.IDLE:
            continue
        full = [
            (day, cost)
            for day, cost, hours in past.get(scope, [])
            if day < today and hours >= FULL_DAY
        ]
        if not full or full[-1][0] != (now.date() - timedelta(days=1)).isoformat():
            continue  # yesterday was not seen whole
        daily = full[-1][1]
        base = [cost for _, cost in full[:-1]][-BASE_DAYS:]
        if len(base) < MIN_BASE_DAYS:
            continue
        usual = sum(base) / len(base)
        if daily - usual < rules.anomaly_min_daily or daily < usual * (
            1 + rules.anomaly_percent / 100
        ):
            continue
        found.append(Anomaly(scope=scope, daily=daily, usual=usual, days=len(base)))
    found.sort(key=lambda a: (a.scope != trend.TOTAL, -(a.daily - a.usual)))
    return found


async def digest_wanted(
    session: AsyncSession, cluster_id: str, week: str, currency: str, now: datetime
) -> bool:
    """Whether this week's digest of the cluster is still to be written: not written yet, and
    there is a last week to write about."""
    key = f"cost.digest:{cluster_id}:{week}"
    if await session.get(AlertOutbox, (DEFAULT_ORG, key)) is not None:
        return False
    days = await session.scalar(
        select(func.count())
        .select_from(CostDaily)
        .where(
            CostDaily.org_id == DEFAULT_ORG,
            CostDaily.cluster_id == cluster_id,
            CostDaily.scope == trend.TOTAL,
            CostDaily.day >= (now.date() - timedelta(days=7)).isoformat(),
            CostDaily.day < now.date().isoformat(),
            CostDaily.cost > 0,
            CostDaily.currency == currency,
        )
    )
    return bool(days)


def _money(value: float, currency: str) -> str:
    return f"{value:,.0f} {currency}" if value >= 100 else f"{value:,.2f} {currency}"


def _where(namespace: str | None, cluster: str) -> str:
    return f"namespace {namespace} in {cluster}" if namespace else cluster


def budget_alert(budget: Budget, cluster: str) -> Alert | None:
    if budget.state in ("ok", "unknown"):
        return None
    share = round(100 * budget.spent / budget.monthly)
    said = _SAID[budget.state].format(share=share)
    month = datetime.now(UTC).strftime("%Y-%m")
    return Alert(
        key=f"cost.budget:{budget.id}:{month}:{budget.state}",
        rule="cost.budget",
        cluster_id=budget.cluster_id,
        cluster=cluster,
        title=f"{budget.name} {said}",
        text=(
            f"{_where(budget.namespace, cluster)}: {_money(budget.spent, budget.currency)} spent "
            f"of {_money(budget.monthly, budget.currency)} this month. At what it costs now the "
            f"month ends at about {_money(budget.forecast, budget.currency)}. "
            "Estimates from KubeiQ's prices, not the cloud bill."
        ),
        link="/cost#budgets",
    )


def anomaly_alert(
    found: list[Anomaly], cluster_id: str, cluster: str, currency: str, now: datetime
) -> Alert | None:
    if not found:
        return None
    first = found[0]
    name = cluster if first.scope == trend.TOTAL else f"Namespace {first.scope} in {cluster}"
    lines = [
        f"{'The whole cluster' if a.scope == trend.TOTAL else a.scope}: "
        f"{_money(a.daily, currency)} yesterday, {_money(a.usual, currency)} on an average day "
        f"of the {a.days} before ({round(100 * a.more)}% more)"
        for a in found[:5]
    ]
    return Alert(
        key=f"cost.anomaly:{cluster_id}:{now.date().isoformat()}",
        rule="cost.anomaly",
        cluster_id=cluster_id,
        cluster=cluster,
        title=f"{name} cost {round(100 * first.more)}% more yesterday than on a usual day",
        text="\n".join(lines) + "\nEstimates from KubeiQ's prices, not the cloud bill.",
        link="/cost",
    )


def digest_due(rules: AlertSettings, now: datetime) -> str | None:
    """The week's key once its digest may go out, else None. A digest that was missed (KubeiQ
    was off on Monday morning) still goes out later that week."""
    year, week, weekday = now.isocalendar()
    late = (weekday - 1, now.hour) >= (rules.digest_weekday, rules.digest_hour)
    return f"{year}-W{week:02d}" if late else None


def digest(
    past: dict[str, list[tuple[str, float, float]]],
    budgets: list[Budget],
    possible: float | None,
    cluster_id: str,
    cluster: str,
    currency: str,
    week: str,
    now: datetime,
) -> Alert | None:
    """Last week in a few lines: what it cost, against the week before, who spent it, what is
    idle and what could be saved."""
    today = now.date()
    last = {(today - timedelta(days=n)).isoformat() for n in range(1, 8)}
    before = {(today - timedelta(days=n)).isoformat() for n in range(8, 15)}

    def total(scope: str, days: set[str]) -> float:
        return sum(cost for day, cost, _ in past.get(scope, []) if day in days)

    spent = total(trend.TOTAL, last)
    if spent <= 0:
        return None
    lines = [f"Last 7 days: {_money(spent, currency)}"]
    earlier = total(trend.TOTAL, before)
    if earlier > 0:
        change = round(100 * (spent / earlier - 1))
        lines[0] += f", {abs(change)}% {'more' if change >= 0 else 'less'} than the 7 days before"
    idle = total(trend.IDLE, last)
    if idle > 0:
        lines.append(f"Idle: {_money(idle, currency)} ({round(100 * idle / spent)}%)")
    spenders = sorted(((total(s, last), s) for s in past if not s.startswith("*")), reverse=True)[
        :3
    ]
    if spenders:
        lines.append(
            "Most: " + ", ".join(f"{s} {_money(c, currency)}" for c, s in spenders if c > 0)
        )
    if possible:
        lines.append(f"Could be saved: about {_money(possible, currency)} a month (see Savings)")
    for b in budgets:
        if b.state != "ok":
            share = round(100 * b.spent / b.monthly)
            lines.append(f"Budget {b.name} {_SAID[b.state].format(share=share)} ({share}% spent)")
    lines.append("Estimates from KubeiQ's prices, not the cloud bill.")
    return Alert(
        key=f"cost.digest:{cluster_id}:{week}",
        rule="cost.digest",
        cluster_id=cluster_id,
        cluster=cluster,
        title=f"{cluster} cost {_money(spent, currency)} last week",
        text="\n".join(lines),
        link="/cost",
    )


async def check(
    session: AsyncSession,
    cluster_id: str,
    cluster: str,
    priced: Priced,
    possible: float | None = None,
    now: datetime | None = None,
) -> list[Alert]:
    """Leave the messages that are due for one cluster. Each is said once: a budget once a month
    per state, an anomaly once a day, the digest once a week. Returns what was left."""
    now = now or datetime.now(UTC)
    rules = await settings(session)
    past = await history(session, cluster_id, 40, now, priced.currency)
    hourly = trend.spent(priced)
    found = await rows(session, cluster_id)
    standing_now = [
        measure(
            row,
            past.get(row.namespace or trend.TOTAL, []),
            hourly.get(row.namespace or trend.TOTAL, 0.0),
            now,
            priced.currency,
        )
        for row in found
    ]
    due: list[Alert | None] = [budget_alert(b, cluster) for b in standing_now]
    due.append(
        anomaly_alert(
            anomalies(past, hourly, rules, now), cluster_id, cluster, priced.currency, now
        )
    )
    week = digest_due(rules, now)
    if week:
        due.append(
            digest(past, standing_now, possible, cluster_id, cluster, priced.currency, week, now)
        )
    left = []
    for alert in due:
        if alert is not None and await outbox.put(session, alert, now, again_after=NEVER):
            left.append(alert)
    await session.commit()
    return left
