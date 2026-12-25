"""The model for a piece of work: every feature that needs one asks here, by the kind of task.
Which connection that is, is decided in ``settings.ai.Choices.pick`` (ADR 0026)."""

from sqlalchemy.ext.asyncio import AsyncSession

from kubeiq.agent.connection import Task
from kubeiq.agent.llm import LiteLLMClient
from kubeiq.core.config import Settings
from kubeiq.settings import ai


async def get_llm(session: AsyncSession, base: Settings, task: Task) -> LiteLLMClient | None:
    """A client for ``task`` within the saved limits, or None when AI is off or not set up.
    ``base`` is the environment's settings; its timeout and retries apply."""
    choices = await ai.load(session, base)
    available = await ai.connections(session, base)
    chosen, fallback = choices.pick(task, set(available))
    if chosen is None:
        return None
    return LiteLLMClient(
        ai.limits(base, choices),
        available[chosen],
        task,
        available[fallback] if fallback else None,
    )
