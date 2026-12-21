"""Model spend: tokens used per day, and the daily cap.

Watch can call a model with nobody at the screen, so there is a ceiling. ``0`` means no cap.
Every model call passes ``LiteLLMClient.complete``, which checks the cap and records here.
"""

from datetime import UTC, datetime

from sqlalchemy.ext.asyncio import AsyncSession

from kubeiq.core.config import Settings
from kubeiq.db.models import DEFAULT_ORG, ModelUsage
from kubeiq.db.session import get_sessionmaker

BUDGET_REACHED = "Today's model budget is used up. An admin can raise it in Settings, AI Model"


def today(now: datetime | None = None) -> str:
    return (now or datetime.now(UTC)).astimezone(UTC).date().isoformat()


async def used_today(session: AsyncSession, org_id: str = DEFAULT_ORG) -> int:
    row = await session.get(ModelUsage, (org_id, today()))
    return (row.prompt_tokens + row.completion_tokens) if row else 0


async def exhausted(session: AsyncSession, settings: Settings) -> bool:
    cap = settings.llm_daily_tokens
    return bool(cap) and await used_today(session) >= cap


async def over(settings: Settings) -> bool:
    if not settings.llm_daily_tokens:
        return False
    async with get_sessionmaker()() as session:
        return await exhausted(session, settings)


async def add(prompt: int, completion: int, org_id: str = DEFAULT_ORG) -> None:
    """Count one model call towards today's total."""
    async with get_sessionmaker()() as session:
        row = await session.get(ModelUsage, (org_id, today()))
        if row is None:
            row = ModelUsage(
                org_id=org_id, day=today(), calls=0, prompt_tokens=0, completion_tokens=0
            )
            session.add(row)
        row.calls += 1
        row.prompt_tokens += prompt
        row.completion_tokens += completion
        await session.commit()
