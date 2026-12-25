"""Model spend: what is used per day, and the daily caps in tokens and in money.

Watch can call a model with nobody at the screen, so there is a ceiling. ``0`` means no cap.
Every model call passes ``LiteLLMClient``, which sets aside what the call may use before it is
sent (``hold``) and replaces that with what it used (``settle``). Checking first and counting
afterwards would let calls that run at the same moment pass the cap together.
"""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from pydantic import BaseModel
from sqlalchemy import delete, func, select
from sqlalchemy.dialects import postgresql, sqlite
from sqlalchemy.ext.asyncio import AsyncSession

from kubeiq.agent.connection import Connection, Task
from kubeiq.core.config import Settings
from kubeiq.db.models import DEFAULT_ORG, ModelHold, ModelUsage, ModelUsageDetail
from kubeiq.db.session import get_sessionmaker

BUDGET_REACHED = "Today's model budget is used up. An admin can raise it in Settings, AI Model"
TOO_LITTLE_LEFT = (
    "What is left of today's model budget is too little for this. "
    "An admin can raise it in Settings, AI Model"
)
NO_PRICE = (
    "The price of this model is not known, so the daily limit in money cannot count it. "
    "An admin can add a daily token budget in Settings, AI Model"
)


class BudgetError(RuntimeError):
    pass


@dataclass
class Spend:
    """What one model call used."""

    connection: Connection
    task: Task
    prompt: int
    completion: int
    cost: float | None  # None: the price is not known
    fell_back: bool = False

    @property
    def tokens(self) -> int:
        return self.prompt + self.completion


def today(now: datetime | None = None) -> str:
    return (now or datetime.now(UTC)).astimezone(UTC).date().isoformat()


class Total(BaseModel):
    """What models used. ``cost`` covers only the tokens whose price is known."""

    calls: int = 0
    tokens: int = 0
    cost: float = 0
    unpriced_tokens: int = 0


async def day_total(session: AsyncSession, org_id: str = DEFAULT_ORG) -> Total:
    row = await session.get(ModelUsage, (org_id, today()), populate_existing=True)
    if row is None:
        return Total()
    tokens = row.prompt_tokens + row.completion_tokens
    return Total(calls=row.calls, tokens=tokens, cost=row.cost, unpriced_tokens=row.unpriced_tokens)


async def exhausted(session: AsyncSession, settings: Settings, org_id: str = DEFAULT_ORG) -> bool:
    """Whether today's caps are reached. ``hold`` decides for each call; this saves starting
    work that would only be refused."""
    used = await day_total(session, org_id)
    tokens, cost = settings.llm_daily_tokens, settings.llm_daily_cost
    return bool((tokens and used.tokens >= tokens) or (cost and used.cost >= cost))


async def _add(session: AsyncSession, model: Any, key: dict[str, str], **amounts: Any) -> None:
    """Add to a counter row, creating it first. The database does the sum, so calls that end
    together all count, and the row stays locked until the transaction ends."""
    postgres = session.get_bind().dialect.name == "postgresql"
    insert: Any = postgresql.insert if postgres else sqlite.insert
    text = {k: v for k, v in amounts.items() if isinstance(v, str)}
    numbers = {k: v for k, v in amounts.items() if k not in text}
    statement = insert(model).values(**key, **amounts)
    await session.execute(
        statement.on_conflict_do_update(
            index_elements=list(key),
            set_={k: getattr(model, k) + v for k, v in numbers.items()} | text,
        )
    )


async def hold(
    settings: Settings,
    tokens: int,
    cost: float | None,
    lasts: float,
    org_id: str = DEFAULT_ORG,
) -> str | None:
    """Set ``tokens`` (and ``cost``) aside for a call of at most ``lasts`` seconds, or raise
    ``BudgetError``. None when there is no cap to keep."""
    if not settings.llm_daily_tokens and not settings.llm_daily_cost:
        return None
    if settings.llm_daily_cost and not settings.llm_daily_tokens and cost is None:
        raise BudgetError(NO_PRICE)
    now, day = datetime.now(UTC), today()
    async with get_sessionmaker()() as session:
        # The first statement locks the day's row: from here on calls decide one after another.
        await _add(session, ModelUsage, {"org_id": org_id, "day": day}, **_counts())
        await session.execute(delete(ModelHold).where(ModelHold.expires_at < now))
        used = await day_total(session, org_id)
        held = (
            await session.execute(
                select(
                    func.coalesce(func.sum(ModelHold.tokens), 0),
                    func.coalesce(func.sum(ModelHold.cost), 0.0),
                ).where(ModelHold.org_id == org_id, ModelHold.day == day)
            )
        ).one()
        _check(settings.llm_daily_tokens, used.tokens, held[0], tokens)
        _check(settings.llm_daily_cost, used.cost, held[1], cost or 0.0)
        row = ModelHold(
            org_id=org_id,
            day=day,
            tokens=tokens,
            cost=cost or 0.0,
            expires_at=now + timedelta(seconds=lasts),
        )
        session.add(row)
        await session.commit()
        return row.id


def _check(cap: float, used: float, held: float, wanted: float) -> None:
    if cap and used >= cap:
        raise BudgetError(BUDGET_REACHED)
    if cap and used + held + wanted > cap:
        raise BudgetError(TOO_LITTLE_LEFT)


async def release(hold_id: str | None) -> None:
    """The call failed: the provider did not say it used anything."""
    if hold_id is None:
        return
    async with get_sessionmaker()() as session:
        await session.execute(delete(ModelHold).where(ModelHold.id == hold_id))
        await session.commit()


def _counts(spend: Spend | None = None) -> dict[str, Any]:
    if spend is None:
        return {
            "calls": 0,
            "prompt_tokens": 0,
            "completion_tokens": 0,
            "cost": 0.0,
            "unpriced_tokens": 0,
        }
    return {
        "calls": 1,
        "prompt_tokens": spend.prompt,
        "completion_tokens": spend.completion,
        "cost": spend.cost or 0.0,
        "unpriced_tokens": spend.tokens if spend.cost is None else 0,
    }


async def settle(hold_id: str | None, spend: Spend, org_id: str = DEFAULT_ORG) -> None:
    """Count one finished call, in place of what was set aside for it."""
    day = {"org_id": org_id, "day": today()}
    counts = _counts(spend)
    async with get_sessionmaker()() as session:
        await _add(session, ModelUsage, day, **counts)
        await _add(
            session,
            ModelUsageDetail,
            day
            | {
                "connection_id": spend.connection.id,
                "task": spend.task.value,
                "model": spend.connection.model[:255],
            },
            connection=spend.connection.name,
            fallbacks=int(spend.fell_back),
            **counts,
        )
        if hold_id is not None:
            await session.execute(delete(ModelHold).where(ModelHold.id == hold_id))
        await session.commit()
