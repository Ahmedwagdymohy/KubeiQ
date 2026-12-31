"""Files KubeiQ wrote that belong in Git: one call to propose them as a pull request.

KubeiQ never applies an admission policy or a compliance fix itself. It writes the files and,
when a Git integration is connected, proposes them. The integration registers itself here with
``use``; until then ``available()`` is false and people copy the files.

    proposals.use(handler)        # once, at startup, by whatever can open pull requests
    await proposals.propose(p)    # -> the pull request's address

Platform code: any product may call it, and it imports none of them.
"""

from collections.abc import Awaitable, Callable

from pydantic import BaseModel, Field


class ProposedFile(BaseModel):
    path: str = Field(min_length=1, max_length=300)  # relative, as it should be in the repository
    content: str = Field(max_length=200_000)


class Proposal(BaseModel):
    title: str = Field(min_length=1, max_length=120)
    summary: str = Field(default="", max_length=4000)  # the pull request's description
    files: list[ProposedFile] = Field(min_length=1, max_length=20)
    cluster_id: str | None = None  # where it is meant for, so the integration can pick a repository
    namespace: str | None = None
    requested_by: str = ""


class NotConnectedError(RuntimeError):
    """Nothing that can open pull requests is connected."""


Handler = Callable[[Proposal], Awaitable[str]]
_handler: Handler | None = None


def use(handler: Handler | None) -> None:
    global _handler
    _handler = handler


def available() -> bool:
    return _handler is not None


async def propose(proposal: Proposal) -> str:
    """The address of the pull request. Errors of the integration reach the caller as they are."""
    if _handler is None:
        raise NotConnectedError("No Git repository is connected")
    return await _handler(proposal)
