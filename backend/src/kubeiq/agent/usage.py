"""Where the model budget went, for Settings, AI Model."""

from datetime import UTC, datetime, timedelta
from typing import Any

from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from kubeiq.agent import budget
from kubeiq.db.models import DEFAULT_ORG, Investigation, ModelUsage, ModelUsageDetail
from kubeiq.investigations.models import UtcDatetime

RECENT = 10


class DayUsage(budget.Total):
    day: str


class ConnectionUsage(budget.Total):
    id: str
    name: str
    model: str
    fallbacks: int = 0  # calls it answered in place of another connection


class TaskUsage(budget.Total):
    task: str


class InvestigationUsage(BaseModel):
    id: str
    cluster_id: str
    namespace: str | None
    created_at: UtcDatetime
    model: str | None
    tokens: int
    cost: float | None  # None: the price of some of it is not known


class UsageReport(BaseModel):
    today: budget.Total
    days: list[DayUsage]  # newest first, only days with use
    connections: list[ConnectionUsage]  # over the same days, most tokens first
    tasks: list[TaskUsage]
    investigations: list[InvestigationUsage]  # the latest that used a model


def _sums(model: Any) -> list[Any]:
    return [
        func.sum(model.calls).label("calls"),
        func.sum(model.prompt_tokens + model.completion_tokens).label("tokens"),
        func.sum(model.cost).label("cost"),
        func.sum(model.unpriced_tokens).label("unpriced_tokens"),
    ]


async def report(session: AsyncSession, days: int, org_id: str = DEFAULT_ORG) -> UsageReport:
    since = budget.today(datetime.now(UTC) - timedelta(days=days - 1))
    detail = ModelUsageDetail

    async def grouped(model: Any, keys: list[Any], *more: Any) -> list[dict[str, Any]]:
        query = (
            select(*keys, *more, *_sums(model))
            .where(model.org_id == org_id, model.day >= since)
            .group_by(*keys)
        )
        return [dict(row) for row in (await session.execute(query)).mappings()]

    by_day = await grouped(ModelUsage, [ModelUsage.day])
    by_connection = await grouped(
        detail,
        [detail.connection_id.label("id"), detail.model],
        func.max(detail.connection).label("name"),
        func.sum(detail.fallbacks).label("fallbacks"),
    )
    by_task = await grouped(detail, [detail.task])
    recent = await session.scalars(
        select(Investigation)
        .where(Investigation.org_id == org_id, Investigation.tokens > 0)
        .order_by(Investigation.created_at.desc())
        .limit(RECENT)
    )

    def size(row: dict[str, Any]) -> int:
        return -int(row["tokens"])

    return UsageReport(
        today=await budget.day_total(session, org_id),
        days=[DayUsage(**r) for r in sorted(by_day, key=lambda r: r["day"], reverse=True)],
        connections=[ConnectionUsage(**r) for r in sorted(by_connection, key=size)],
        tasks=[TaskUsage(**r) for r in sorted(by_task, key=size)],
        investigations=[
            InvestigationUsage(
                id=row.id,
                cluster_id=row.cluster_id,
                namespace=row.namespace,
                created_at=row.created_at,
                model=row.llm_model,
                tokens=row.tokens or 0,
                cost=row.cost,
            )
            for row in recent
        ],
    )
