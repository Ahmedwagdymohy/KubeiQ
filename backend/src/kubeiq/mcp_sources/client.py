"""One conversation with an MCP server somebody else runs (ADR 0055).

Everything that comes back is text from outside: tool names, descriptions, schemas and results.
This module bounds it and says what it saw; it never decides what the agent may call.

- Streamable HTTP only. KubeiQ never starts a program for a server (no stdio).
- The address is checked before every connection: never a cloud metadata service, plain http
  only inside your network. Private addresses are allowed, as for AI endpoints (ADR 0026):
  the MCP servers of monitoring and ticket systems live there. An install told not to
  (``KUBEIQ_ALLOW_PRIVATE_SOURCES=false``) calls public addresses only.
  ``core.addresses.check_source_address`` makes that decision.
- The connection goes to the very address that was checked, not to the name again.
- Redirects are not followed, and proxy settings and ``.netrc`` of the environment are not used,
  so the saved headers go to the checked host only.
- An answer is bounded whichever way it comes: one JSON body, or a stream of events.
- KubeiQ offers the server nothing back: no sampling, no elicitation, no roots.
"""

import asyncio
import hashlib
import json
import re
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

import httpx2
from mcp import Client
from mcp.client.streamable_http import streamable_http_client

from kubeiq.core import addresses
from kubeiq.security.text import clean

CONNECT_SECONDS = 8.0
CALL_SECONDS = 20.0  # one tool call, everything included
LIST_SECONDS = 20.0
MAX_URL = 2048
MAX_TOOLS = 200
MAX_DESCRIPTION = 300
MAX_SCHEMA = 8000  # characters of JSON
MAX_RESULT = 4000
MAX_EVENT = 256 * 1024  # bytes of one answer from the server
MAX_STREAM = 4 * MAX_EVENT  # bytes of one response when it is a stream of events
TOO_LARGE = "Its answer is too large"
_NAME = re.compile(r"[A-Za-z0-9_.-]{1,64}")
# Never evaluated from a schema somebody else wrote: a regular expression can be made to run
# for ever, and a reference can point outside the schema.
_NOT_EVALUATED = {"pattern", "patternProperties", "format", "$ref", "$dynamicRef", "$id"}


class SourceError(Exception):
    """The server could not be used. The text is KubeiQ's own and safe to show."""


class ChangedError(SourceError):
    """A tool is not what the administrator reviewed."""


@dataclass(frozen=True)
class Listed:
    """A tool as the server describes it now."""

    name: str
    description: str  # cleaned and cut: for showing, never for following
    schema: dict[str, Any]  # what arguments are checked against
    read_only: bool  # the server's own claim (readOnlyHint), nothing more
    seen: str  # changes when the name, description, schema or hints change


async def check_address(url: str) -> addresses.IPAddress:
    """The address to connect to. Refuses one KubeiQ must not call. Looks the name up."""
    try:
        parts = urlsplit(url)
        _ = parts.port
    except ValueError:
        raise SourceError("This is not a valid address") from None
    if len(url) > MAX_URL or not url.isascii() or any(c.isspace() for c in url):
        raise SourceError("This is not a valid address")
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise SourceError("The address must start with https:// or http://")
    if parts.username or parts.password or parts.query or parts.fragment:
        raise SourceError("The address must be plain. Put a key in a header, not in the address")
    try:
        found = await asyncio.to_thread(addresses.check_source_address, url, "An MCP server")
    except ValueError as exc:  # AddressError; its text is ready to show
        raise SourceError(str(exc)) from None
    if parts.scheme == "http" and not all(a.is_private or a.is_loopback for a in found):
        raise SourceError("Plain http is only allowed inside your network. Use https")
    return found[0]


class _Counted(httpx2.AsyncByteStream):
    """A response body that stops at ``limit`` bytes."""

    def __init__(self, inner: Any, limit: int, over: list[bool]) -> None:
        self._inner, self._limit, self._over = inner, limit, over

    async def __aiter__(self) -> AsyncIterator[bytes]:
        read = 0
        async for chunk in self._inner:
            read += len(chunk)
            if read > self._limit:
                self._over.append(True)
                raise httpx2.StreamError(TOO_LARGE)
            yield chunk

    async def aclose(self) -> None:
        await self._inner.aclose()


class _Checked(httpx2.AsyncBaseTransport):
    """Every request goes to the one address that was checked, for the one origin it was
    checked for, and its answer is counted. With TLS the certificate must be for the name."""

    def __init__(self, url: str, address: addresses.IPAddress) -> None:
        self._origin = _origin(httpx2.URL(url))
        self._address = str(address)
        self._inner = httpx2.AsyncHTTPTransport(trust_env=False)
        self.over: list[bool] = []  # an answer went past its limit

    async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
        if _origin(request.url) != self._origin:
            raise httpx2.UnsupportedProtocol("Not the address that was checked")
        host = request.url.host
        request.url = request.url.copy_with(host=self._address)
        request.extensions = {**request.extensions, "sni_hostname": host}
        response = await self._inner.handle_async_request(request)
        kind = response.headers.get("content-type", "").lower()
        if response.headers.get("content-encoding", "identity").lower() != "identity":
            # A packed body is small on the wire and large in memory.
            await response.aclose()
            self.over.append(True)
            raise httpx2.StreamError(TOO_LARGE)
        limit = MAX_STREAM if kind.startswith("text/event-stream") else MAX_EVENT
        response.stream = _Counted(response.stream, limit, self.over)
        return response

    async def aclose(self) -> None:
        await self._inner.aclose()


def _origin(url: httpx2.URL) -> tuple[str, str, int | None]:
    return url.scheme, url.host.lower(), url.port or {"http": 80, "https": 443}.get(url.scheme)


def _seen(tool: Any) -> str:
    """Everything a reviewer judged a tool by, as one value."""
    hints = tool.annotations.model_dump(mode="json", exclude_none=True) if tool.annotations else {}
    said = {
        "name": tool.name,
        "title": tool.title,
        "description": tool.description,
        "schema": tool.input_schema,
        "hints": hints,
    }
    return hashlib.sha256(json.dumps(said, sort_keys=True, default=str).encode()).hexdigest()


def _plain(schema: Any, depth: int = 0) -> Any:
    """The schema without the parts KubeiQ will not evaluate, and no deeper than a form is."""
    if depth > 12:
        return {}
    if isinstance(schema, dict):
        return {str(k): _plain(v, depth + 1) for k, v in schema.items() if k not in _NOT_EVALUATED}
    if isinstance(schema, list):
        return [_plain(v, depth + 1) for v in schema[:100]]
    return schema


def evaluated(schema: dict[str, Any]) -> dict[str, Any]:
    """A stored schema as it may be validated against: without what KubeiQ never evaluates."""
    plain = _plain(schema)
    return plain if isinstance(plain, dict) else {}


def _listed(tool: Any) -> Listed | None:
    """None for a tool KubeiQ cannot offer: an odd name, or a schema too large to review."""
    if not isinstance(tool.name, str) or not _NAME.fullmatch(tool.name):
        return None
    schema = _plain(tool.input_schema or {})
    if not isinstance(schema, dict) or schema.get("type", "object") != "object":
        return None
    if len(json.dumps(schema, default=str)) > MAX_SCHEMA:
        return None
    hints = tool.annotations
    return Listed(
        name=tool.name,
        description=clean(tool.description or "", MAX_DESCRIPTION),
        schema=schema,
        read_only=bool(hints and hints.read_only_hint is True),
        seen=_seen(tool),
    )


def _flat(exc: BaseException) -> list[BaseException]:
    """The errors inside the groups the SDK's tasks raise, and their causes."""
    found: list[BaseException] = []

    def walk(e: BaseException) -> None:
        if isinstance(e, BaseExceptionGroup):
            for inner in e.exceptions:
                walk(inner)
        else:
            found.append(e)
            if e.__cause__ is not None:
                walk(e.__cause__)

    walk(exc)
    return found


def _why(exc: BaseException, answered: list[int]) -> str:
    """One of KubeiQ's own sentences. What the server wrote is never repeated.
    ``answered``: the HTTP status codes the server gave."""
    found = _flat(exc)
    if any(300 <= code < 400 for code in answered):
        return "It answered with a redirect, which KubeiQ does not follow"
    if refused := next((code for code in answered if code in (401, 403)), None):
        return f"It refused the sign-in ({refused}). Check the header"
    if any(isinstance(e, TimeoutError | httpx2.TimeoutException) for e in found):
        return "It did not answer in time"
    if any(isinstance(e, httpx2.TransportError | OSError) for e in found):
        return "It could not be reached"
    if failed := next((code for code in answered if code >= 400), None):
        return f"It answered {failed}, not like an MCP server"
    return "It did not answer like an MCP server"


@asynccontextmanager
async def _session(url: str, headers: dict[str, str], seconds: float) -> AsyncIterator[Client]:
    transport = _Checked(url, await check_address(url))
    answered: list[int] = []

    async def note(response: httpx2.Response) -> None:
        answered.append(response.status_code)

    try:
        async with (
            asyncio.timeout(seconds),
            httpx2.AsyncClient(
                # Nothing packed: the limit on an answer counts the bytes that arrive.
                headers={**headers, "Accept-Encoding": "identity"},
                follow_redirects=False,
                trust_env=False,
                transport=transport,
                timeout=httpx2.Timeout(seconds, connect=CONNECT_SECONDS),
                event_hooks={"response": [note]},
            ) as http,
            Client(
                streamable_http_client(url, http_client=http, max_sse_event_size=MAX_EVENT),
                read_timeout_seconds=seconds,
            ) as client,
        ):
            yield client
    except Exception as exc:  # also TimeoutError, and the groups the SDK's tasks raise
        # Our own refusal (the tool changed) comes back out of those groups as it went in.
        ours = next((e for e in _flat(exc) if isinstance(e, SourceError)), None)
        if ours is None and transport.over:
            ours = SourceError(TOO_LARGE)
        raise ours or SourceError(_why(exc, answered)) from None


async def _tools(client: Client) -> list[Any]:
    tools: list[Any] = []
    cursor: str | None = None
    while len(tools) < MAX_TOOLS:
        page = await client.list_tools(cursor=cursor)
        tools += page.tools
        cursor = page.next_cursor
        if not cursor:
            break
    return tools[:MAX_TOOLS]


async def list_tools(url: str, headers: dict[str, str]) -> list[Listed]:
    """What the server offers now, without the tools KubeiQ cannot offer."""
    async with _session(url, headers, LIST_SECONDS) as client:
        tools = await _tools(client)
    listed = [t for t in map(_listed, tools) if t is not None]
    return list({t.name: t for t in listed}.values())


async def call(
    url: str, headers: dict[str, str], name: str, arguments: dict[str, Any], pin: str
) -> tuple[bool, str]:
    """(worked, the text of the answer): cleaned, with secrets masked, cut to ``MAX_RESULT``.

    The tool is looked at again first. ``ChangedError`` when it is not what was reviewed
    (``pin``): a server must not turn a reviewed tool into another one afterwards.
    """
    async with _session(url, headers, CALL_SECONDS) as client:
        now = next((t for t in await _tools(client) if t.name == name), None)
        if now is None:
            raise ChangedError("The server no longer offers this tool")
        if _seen(now) != pin:
            raise ChangedError("The tool changed since it was reviewed")
        result = await client.call_tool(name, arguments)
    parts: list[str] = []
    left_out = 0
    for item in result.content:
        text = getattr(item, "text", None)
        if isinstance(text, str):
            parts.append(text)
        else:
            left_out += 1
    if left_out:
        parts.append(f"({left_out} part{'' if left_out == 1 else 's'} that are not text left out)")
    return not result.is_error, clean("\n".join(parts), MAX_RESULT, lines=True)
