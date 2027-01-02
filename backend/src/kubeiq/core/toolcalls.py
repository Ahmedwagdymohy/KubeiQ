"""Every tool call an agent makes, offered to whoever wants to record it.

KubeiQ's own agent (investigations, chat) and outside agents (MCP) read a cluster through tools.
Core records what its activity log always did. An extension can ask for more: ``use(sink)``
gets every call with who made it, for which agent and in which session. Without a sink nothing
is measured or stored, so this costs the free core nothing.

Who is acting travels in a context variable, because the tools themselves do not know:

    with toolcalls.acting("doctor", actor="kubeiq", session=investigation_id, cluster_id=...):
        ...                       # every tool the agent runs in here carries that identity
"""

from collections.abc import Awaitable, Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass

from loguru import logger
from pydantic import BaseModel


@dataclass(frozen=True)
class Acting:
    agent: str  # "doctor", "chat", "mcp"
    actor: str  # a username, or "kubeiq" when the platform acts by itself
    session: str | None = None  # the investigation, or the client's session
    token: str | None = None  # the name of the API token, for calls from outside
    cluster_id: str | None = None


class ToolCall(BaseModel):
    agent: str
    actor: str
    session: str | None = None
    token: str | None = None
    tool: str
    cluster_id: str | None = None
    namespace: str | None = None
    target: str | None = None
    ok: bool = True
    refused: bool = False  # the caller's access did not cover it
    ms: int = 0


Sink = Callable[[ToolCall], Awaitable[None]]
_sink: Sink | None = None
_acting: ContextVar[Acting | None] = ContextVar("kubeiq_acting", default=None)
UNKNOWN = Acting(agent="doctor", actor="kubeiq")


def use(sink: Sink | None) -> None:
    global _sink
    _sink = sink


def enabled() -> bool:
    return _sink is not None


def current() -> Acting:
    return _acting.get() or UNKNOWN


def enter(who: Acting) -> None:
    """For the rest of this request or task. A request runs in its own context, so nothing
    leaks into the next one."""
    _acting.set(who)


@contextmanager
def acting(
    agent: str,
    actor: str,
    session: str | None = None,
    token: str | None = None,
    cluster_id: str | None = None,
) -> Iterator[None]:
    marker = _acting.set(Acting(agent, actor, session, token, cluster_id))
    try:
        yield
    finally:
        _acting.reset(marker)


async def emit(call: ToolCall) -> None:
    """Never raises: recording a call must not change what the call did."""
    if _sink is None:
        return
    try:
        await _sink(call)
    except Exception as exc:
        logger.warning("A tool call was not recorded: {}", exc)
