"""Approve in chat: the interface a later phase plugs into (ADR 0047).

The bot owns everything about the chat side, and a handler owns the thing being approved:

- the bot posts the request with Approve and Reject buttons, checks the signature of the press,
  finds the KubeiQ user behind the chat account, checks that user may change that cluster and
  namespace, refuses a request that expired, and records the decision in Activity;
- the handler is told who decided what, and does it.

A button carries the request's kind and id and nothing else. The handler reads the facts (which
cluster, which command) from its own store by that id: text that travelled through a chat tool is
never trusted to say what gets run.

Nothing is registered in this release: the buttons exist once a feature registers a handler.

    from kubeiq.chatbot import approvals

    async def decide(session, decision):          # an ``approvals.Handler``
        ...
        return approvals.Outcome(ok=True, message="Applied")

    approvals.register("fix", lookup, decide)   # lookup: the request by its id, or None
    await approvals.request(session, approvals.ApprovalRequest(kind="fix", id=..., ...))
"""

from collections.abc import Awaitable, Callable
from datetime import datetime

from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from kubeiq.chatbot.models import ChatActor

KIND = r"^[a-z][a-z0-9_]{0,31}$"
ID = r"^[A-Za-z0-9_-]{1,64}$"


class ApprovalRequest(BaseModel):
    """What a feature asks people to approve. The texts are shown; they must be redacted and
    cleaned by whoever makes the request."""

    kind: str = Field(pattern=KIND)  # which handler decides
    id: str = Field(pattern=ID)  # the handler's own id for it
    cluster_id: str = Field(min_length=1, max_length=512)
    namespace: str | None = Field(default=None, max_length=255)
    # What the person who decides must be allowed to do there, as a KubeiQ user.
    permission: str = Field(default="fix", pattern=r"^[a-z_]{1,32}$")
    title: str = Field(min_length=1, max_length=200)
    summary: str = Field(default="", max_length=1500)
    command: str | None = Field(default=None, max_length=2000)  # shown, never run from chat
    link: str | None = Field(default=None, max_length=1000)  # the same request in the app
    expires_at: datetime


class Decision(BaseModel):
    """One press of a button, after the bot checked everything that is the bot's to check."""

    kind: str
    id: str
    approve: bool
    actor: ChatActor  # ``actor.username`` is set: an unlinked account never gets this far
    at: datetime


class Outcome(BaseModel):
    ok: bool
    message: str = Field(max_length=500)  # said in the thread


Handler = Callable[[AsyncSession, Decision], Awaitable[Outcome]]
# What the handler knows about a request, for the checks the bot makes before calling it. None
# when there is no such request (any more).
Lookup = Callable[[AsyncSession, str], Awaitable[ApprovalRequest | None]]

_handlers: dict[str, tuple[Lookup, Handler]] = {}


def register(kind: str, lookup: Lookup, handler: Handler) -> None:
    """Once, at start-up, by the feature that owns ``kind``."""
    if kind in _handlers:
        raise ValueError(f"Approvals of kind {kind} are already handled")
    _handlers[kind] = (lookup, handler)


def unregister(kind: str) -> None:
    _handlers.pop(kind, None)


def handler_for(kind: str) -> tuple[Lookup, Handler] | None:
    return _handlers.get(kind)


async def request(session: AsyncSession, wanted: ApprovalRequest) -> int:
    """Post the request to the channels whose project covers its cluster and namespace. Returns
    how many channels got it: 0 when the bot is not set up for that, which the caller must treat
    as "ask in the app instead"."""
    from kubeiq.chatbot import slack  # late: slack imports this module for the types

    return await slack.post_approval(session, wanted)
