"""The MCP servers an admin added, and which of their tools the agent may call (ADR 0055).

Nothing is callable until an admin ticks it, and a tick holds for the tool as it was reviewed:
when its name, description, schema or hints change, the tick is taken away until someone looks
again. Tools the server does not mark read-only cannot be ticked at all.
"""

import json
import re
from datetime import UTC, datetime
from typing import Any, Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, Field, SecretStr
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from kubeiq.db.models import DEFAULT_ORG, McpSource, McpSourceTool
from kubeiq.mcp_sources import client
from kubeiq.mcp_sources.client import Listed, SourceError
from kubeiq.settings.crypto import SecretError, decrypt, encrypt

MAX_SOURCES = 10
MAX_HEADERS = 5
MAX_HEADER_VALUE = 4096
HEADERS_AGAIN = "Enter the headers again: they were saved for another address"
_HEADER = re.compile(r"[A-Za-z0-9-]{1,64}")
# Headers that belong to the connection, not to whoever signs in.
_NOT_OURS = {
    "host",
    "content-length",
    "content-type",
    "accept",
    "connection",
    "transfer-encoding",
    "mcp-session-id",
    "mcp-protocol-version",
    "user-agent",
    "accept-encoding",
}
# What the agent may put in a call's arguments. "identifiers": names, namespaces, kinds, times
# and numbers. "text": anything, so also lines of a log or a message read in a cluster.
ArgumentMode = Literal["identifiers", "text"]
IDENTIFIERS: ArgumentMode = "identifiers"


class SourceIn(BaseModel):
    name: str = Field(min_length=1, max_length=60)
    url: str = Field(min_length=1, max_length=client.MAX_URL)
    # Write-only. None keeps what is saved; an empty one removes them.
    headers: dict[str, SecretStr] | None = Field(default=None, max_length=MAX_HEADERS)
    enabled: bool = True
    # None keeps what is saved. A new server starts with identifiers only.
    argument_mode: ArgumentMode | None = None


class TickIn(BaseModel):
    """The tools the agent may call, each with the ``seen`` value the admin was shown."""

    allowed: dict[str, str] = Field(max_length=client.MAX_TOOLS)


class ToolOut(BaseModel):
    name: str
    description: str
    arguments: list[str]
    read_only: bool
    allowed: bool
    changed: bool  # it was ticked, then became something else
    seen: str


class SourceOut(BaseModel):
    id: str
    name: str
    url: str
    header_names: list[str]
    enabled: bool
    argument_mode: ArgumentMode
    checked_at: datetime | None
    problem: str | None
    tools: list[ToolOut]


def _name(value: str) -> str:
    name = " ".join(value.split())
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 ._-]{0,59}", name):
        raise SourceError("Use letters, digits, spaces, dots, dashes and underscores in the name")
    return name


def _headers(given: dict[str, SecretStr]) -> dict[str, str]:
    headers: dict[str, str] = {}
    for name, secret in given.items():
        value = secret.get_secret_value().strip()
        if not _HEADER.fullmatch(name) or name.lower() in _NOT_OURS:
            raise SourceError(f"{name[:64]} cannot be used as a header")
        if not value or len(value) > MAX_HEADER_VALUE or not value.isascii():
            raise SourceError(f"The value of {name} is empty, too long or not plain text")
        if any(ord(c) < 0x20 or ord(c) == 0x7F for c in value):
            raise SourceError(f"The value of {name} must be one line")
        headers[name] = value
    return headers


def headers_of(row: McpSource) -> dict[str, str]:
    """The saved headers. ``SourceError`` when they can no longer be read (another secret key)."""
    if not row.headers:
        return {}
    try:
        return dict(json.loads(decrypt(row.headers)))
    except (SecretError, ValueError):
        raise SourceError("The saved headers can no longer be read. Enter them again") from None


def mode_of(row: McpSource) -> ArgumentMode:
    """Anything that is not a clear "text" is the careful side."""
    return "text" if row.argument_mode == "text" else IDENTIFIERS


def _host(url: str) -> str:
    parts = urlsplit(url)
    return f"{parts.scheme}://{parts.netloc}".lower()


async def rows(session: AsyncSession) -> list[McpSource]:
    found = await session.scalars(
        select(McpSource).where(McpSource.org_id == DEFAULT_ORG).order_by(McpSource.name)
    )
    return list(found.all())


async def get(session: AsyncSession, source_id: str) -> McpSource | None:
    row = await session.get(McpSource, source_id)
    return row if row is not None and row.org_id == DEFAULT_ORG else None


async def tools_of(session: AsyncSession, source_id: str) -> list[McpSourceTool]:
    found = await session.scalars(
        select(McpSourceTool)
        .where(McpSourceTool.source_id == source_id)
        .order_by(McpSourceTool.name)
    )
    return list(found.all())


async def view(session: AsyncSession, row: McpSource) -> SourceOut:
    tools = await tools_of(session, row.id)
    return SourceOut(
        id=row.id,
        name=row.name,
        url=row.url,
        header_names=list(row.header_names or []),
        enabled=row.enabled,
        argument_mode=mode_of(row),
        checked_at=row.checked_at,
        problem=row.problem,
        tools=[
            ToolOut(
                name=t.name,
                description=t.description,
                arguments=sorted(_schema(t).get("properties", {}))[:20],
                read_only=t.read_only,
                allowed=usable(t),
                changed=t.changed,
                seen=t.seen,
            )
            for t in tools
        ],
    )


def _schema(tool: McpSourceTool) -> dict[str, Any]:
    try:
        schema = json.loads(tool.schema)
    except ValueError:
        return {}
    return schema if isinstance(schema, dict) else {}


def usable(tool: McpSourceTool) -> bool:
    """Ticked, read-only, and still the tool that was reviewed."""
    return tool.allowed and tool.read_only and tool.pin == tool.seen


async def save(session: AsyncSession, body: SourceIn, saved: McpSource | None) -> McpSource:
    """Add or edit a source. The address is checked here; the server is not called."""
    name, url = _name(body.name), body.url.strip()
    await client.check_address(url)
    if saved is None:
        count = await session.scalar(
            select(func.count()).select_from(McpSource).where(McpSource.org_id == DEFAULT_ORG)
        )
        if int(count or 0) >= MAX_SOURCES:
            raise SourceError(f"There can be {MAX_SOURCES} MCP servers. Remove one first")
    moved = saved is not None and _host(saved.url) != _host(url)
    if body.headers is None and moved and saved is not None and saved.headers:
        # Write-only headers must not be readable by pointing them at another server.
        raise SourceError(HEADERS_AGAIN)
    row = saved or McpSource(name=name, url=url)
    if body.headers is not None:
        headers = _headers(body.headers)
        row.headers = encrypt(json.dumps(headers)) if headers else None
        row.header_names = sorted(headers)
    row.name, row.enabled = name, body.enabled
    if body.argument_mode is not None or saved is None:
        row.argument_mode = body.argument_mode or IDENTIFIERS
    if saved is not None and saved.url != url:
        # Another address is another server: nothing reviewed there carries over.
        for tool in await tools_of(session, saved.id):
            await session.delete(tool)
        row.checked_at, row.problem = None, None
        if body.argument_mode is None:
            row.argument_mode = IDENTIFIERS
    row.url = url
    session.add(row)
    await session.commit()
    await session.refresh(row)
    return row


async def remove(session: AsyncSession, row: McpSource) -> None:
    for tool in await tools_of(session, row.id):
        await session.delete(tool)
    await session.delete(row)
    await session.commit()


async def refresh(session: AsyncSession, row: McpSource) -> list[str]:
    """Ask the server what it offers now. Returns the tools that lost their tick."""
    now = datetime.now(UTC)
    try:
        listed = await client.list_tools(row.url, headers_of(row))
    except SourceError as exc:
        row.checked_at, row.problem = now, str(exc)[:300]
        await session.commit()
        raise
    lost = await _merge(session, row, listed)
    row.checked_at, row.problem = now, None
    await session.commit()
    return lost


async def _merge(session: AsyncSession, row: McpSource, listed: list[Listed]) -> list[str]:
    known = {t.name: t for t in await tools_of(session, row.id)}
    lost: list[str] = []
    for tool in listed:
        old = known.pop(tool.name, None)
        if old is None:
            old = McpSourceTool(source_id=row.id, name=tool.name, seen=tool.seen)
            session.add(old)
        if old.allowed and (old.pin != tool.seen or not tool.read_only):
            old.allowed, old.changed = False, True
            lost.append(tool.name)
        old.description, old.schema = tool.description, json.dumps(tool.schema)
        old.read_only, old.seen = tool.read_only, tool.seen
    for gone in known.values():  # the server no longer offers it
        if gone.allowed:
            lost.append(gone.name)
        await session.delete(gone)
    return lost


async def tick(session: AsyncSession, row: McpSource, body: TickIn) -> tuple[list[str], list[str]]:
    """Set which tools the agent may call. Returns (newly allowed, no longer allowed)."""
    tools = {t.name: t for t in await tools_of(session, row.id)}
    for name, seen in body.allowed.items():
        tool = tools.get(name)
        if tool is None:
            raise SourceError(f"{name[:64]} is not a tool of this server. Refresh the list")
        if not tool.read_only:
            raise SourceError(f"{name} may change things, so the agent cannot be given it")
        if tool.seen != seen:
            raise SourceError(f"{name} changed while you were looking. Review it again")
    added: list[str] = []
    dropped: list[str] = []
    for name, tool in tools.items():
        want = name in body.allowed
        if want and not usable(tool):
            added.append(name)
        elif not want and tool.allowed:
            dropped.append(name)
        tool.allowed = want
        tool.pin = tool.seen if want else None
        if want:
            tool.changed = False
    await session.commit()
    return added, dropped


async def untick(session: AsyncSession, tool_id: str) -> None:
    """A call found the tool changed: it waits for a review."""
    tool = await session.get(McpSourceTool, tool_id)
    if tool is not None:
        tool.allowed, tool.changed = False, True
        await session.commit()


async def offered(session: AsyncSession) -> list[tuple[McpSource, McpSourceTool]]:
    """Every tool the agent may call now, with its server."""
    found = await session.execute(
        select(McpSource, McpSourceTool)
        .join(McpSourceTool, McpSourceTool.source_id == McpSource.id)
        .where(
            McpSource.org_id == DEFAULT_ORG,
            McpSource.enabled.is_(True),
            McpSourceTool.allowed.is_(True),
            McpSourceTool.read_only.is_(True),
        )
        .order_by(McpSource.name, McpSourceTool.name)
    )
    return [(s, t) for s, t in found.all() if usable(t)]
