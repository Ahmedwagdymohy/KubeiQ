"""The MCP endpoint, ``POST /api/v1/mcp``: checks who is calling, then hands over to the SDK."""

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.types import Receive, Scope, Send

from kubeiq.api.v1 import oauth
from kubeiq.auth.deps import (
    LoginThrottle,
    Principal,
    SignedInUser,
    current_principal,
    mcp_endpoint,
    reads,
)
from kubeiq.core.config import get_settings
from kubeiq.db.session import get_session
from kubeiq.mcp import context

router = APIRouter(tags=["mcp"])
calls = LoginThrottle(limit=120, window=60)  # per token


class _HandOver(Response):
    """Lets the MCP SDK read the request and write the answer."""

    def __init__(self, manager: StreamableHTTPSessionManager) -> None:
        super().__init__()
        self.manager = manager

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        await self.manager.handle_request(scope, receive, send)


def origin_ok(origin: str | None) -> bool:
    """MCP clients are programs and send no Origin; browsers always do on a POST.

    Matching it against Host would let DNS rebinding through (both are the attacker's name), so
    only origins an admin configured (KUBEIQ_CORS_ORIGINS) pass.
    """
    if origin is None:
        return True
    if origin == "null":  # a page without an address of its own: never
        return False
    return origin.rstrip("/") in {o.rstrip("/") for o in get_settings().cors_origins}


async def caller(
    request: Request, session: Annotated[AsyncSession, Depends(get_session)]
) -> Principal:
    """Who is calling, as on every route. A caller without a working token is also told where an
    MCP client starts to get one (RFC 9728), which is how clients find the OAuth flow."""
    try:
        return await current_principal(request, session)
    except HTTPException as exc:
        if exc.status_code != status.HTTP_401_UNAUTHORIZED:
            raise
        sent = "authorization" in request.headers
        hint = oauth.challenge(request, "invalid_token" if sent else None)
        # The hint names KubeiQ by the address of the request: a cache must not keep it.
        headers = {"WWW-Authenticate": hint, "Cache-Control": "no-store"}
        raise HTTPException(exc.status_code, exc.detail, headers=headers) from None


class ContextOut(BaseModel):
    kind: context.Kind
    path: str
    content: str
    append: bool


@router.get("/mcp/context", response_model=list[ContextOut])
async def context_files(request: Request, _: SignedInUser) -> list[ContextOut]:
    """Files that tell a coding agent when and how to use these tools. No address, no token."""
    tools = request.app.state.mcp_tools
    return [ContextOut(kind=kind, **vars(context.build(kind, tools))) for kind in context.KINDS]


# Only POST: stateless MCP has no stream to open (GET) and no session to end (DELETE), and the
# protocol asks for 405 there.
@router.post("/mcp", include_in_schema=False)
@reads
@mcp_endpoint
async def mcp(
    request: Request,
    user: Annotated[Principal, Depends(caller)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> Response:
    if not origin_ok(request.headers.get("origin")):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "This page may not use KubeiQ's MCP server")
    if user.token is None:
        # Cookies would let web pages in, and the master key does not belong in an AI tool.
        raise HTTPException(
            status.HTTP_403_FORBIDDEN,
            "Use a personal API token, or connect the tool. Both are in KubeiQ under Settings, "
            "API Tokens",
        )
    if not calls.allow(user.token.id):
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, "Too many requests. Slow down")
    # A tool call can wait most of a minute for a scan; do not hold a connection meanwhile.
    await session.close()
    request.state.principal = user
    return _HandOver(request.app.state.mcp)
