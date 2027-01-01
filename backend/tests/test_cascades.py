"""Rows that hang on another row go when it goes, on SQLite too (review B, L7). SQLite does not
act on ``ON DELETE CASCADE`` here, so the code that deletes the parent deletes them by name."""

import asyncio
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from kubeiq.auth import mcp_oauth
from kubeiq.db.models import McpSource, McpSourceTool, OAuthClient, OAuthCode, OAuthGrant
from kubeiq.db.session import get_sessionmaker
from kubeiq.mcp_sources import service as mcp_sources
from tests.database import POSTGRES_URL

BACK = "http://localhost:53682/callback"


def in_db[T](work: Callable[[AsyncSession], Awaitable[T]]) -> T:
    async def run() -> T:
        async with get_sessionmaker()() as session:
            return await work(session)

    return asyncio.run(run())


async def _count(session: AsyncSession, model: Any) -> int:
    return int(await session.scalar(select(func.count()).select_from(model)) or 0)


def _user(client: TestClient) -> str:
    made = client.post("/api/v1/users", json={"username": "dev", "password": "dev-password"})
    assert made.status_code == 201, made.text
    return str(made.json()["id"])


def _code(client_id: str, user_id: str, at: datetime) -> OAuthCode:
    return OAuthCode(
        code_hash="c" * 64,
        client_id=client_id,
        user_id=user_id,
        redirect_uri=BACK,
        challenge="x" * 43,
        expires_at=at + timedelta(days=3650),  # so only the tool's end can remove it
    )


def _grant(client_id: str, user_id: str, at: datetime) -> OAuthGrant:
    return OAuthGrant(
        client_id=client_id,
        user_id=user_id,
        client_name="Old tool",
        access_hash="a" * 64,
        access_expires_at=at + timedelta(hours=1),
        refresh_hash="r" * 64,
        expires_at=at + timedelta(days=90),
    )


@pytest.mark.skipif(bool(POSTGRES_URL), reason="Postgres cascades; the tests below hold anyway")
def test_this_database_does_not_cascade_by_itself(client: TestClient) -> None:
    async def pragma(session: AsyncSession) -> int:
        return int((await session.execute(text("PRAGMA foreign_keys"))).scalar() or 0)

    assert in_db(pragma) == 0  # which is why the tests below mean something


def test_a_forgotten_tool_takes_its_codes_with_it(client: TestClient) -> None:
    user_id = _user(client)
    now = datetime.now(UTC)

    async def work(session: AsyncSession) -> tuple[int, int]:
        old = OAuthClient(name="Old tool", redirect_uris=[BACK])
        old.created_at = now - timedelta(days=400)  # nobody connected it: forgotten
        session.add(old)
        await session.flush()
        session.add(_code(old.id, user_id, now))
        await session.commit()
        await mcp_oauth.register(session, "New tool", [BACK])
        return await _count(session, OAuthClient), await _count(session, OAuthCode)

    assert in_db(work) == (1, 0)


def test_a_removed_user_takes_their_connections_and_codes(client: TestClient) -> None:
    user_id = _user(client)
    now = datetime.now(UTC)

    async def add(session: AsyncSession) -> None:
        tool = OAuthClient(name="Old tool", redirect_uris=[BACK])
        session.add(tool)
        await session.flush()
        session.add_all([_code(tool.id, user_id, now), _grant(tool.id, user_id, now)])
        await session.commit()

    in_db(add)
    assert client.delete(f"/api/v1/users/{user_id}").status_code == 204

    async def left(session: AsyncSession) -> tuple[int, int]:
        return await _count(session, OAuthGrant), await _count(session, OAuthCode)

    assert in_db(left) == (0, 0)


def test_a_removed_mcp_source_takes_its_tools(client: TestClient) -> None:
    async def work(session: AsyncSession) -> tuple[int, int]:
        source = McpSource(name="Runbooks", url="https://mcp.example.com/mcp")
        session.add(source)
        await session.flush()
        session.add(McpSourceTool(source_id=source.id, name="search", seen="s" * 64))
        await session.commit()
        await mcp_sources.remove(session, source)
        return await _count(session, McpSource), await _count(session, McpSourceTool)

    assert in_db(work) == (0, 0)
