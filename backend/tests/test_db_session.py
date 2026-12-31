"""SQLite connections: an interrupted close must not keep the server from shutting down."""

import asyncio
from pathlib import Path

import pytest
from sqlalchemy import text

from kubeiq.core import config
from kubeiq.db import session
from kubeiq.db.session import SqliteConnection, connect_sqlite


async def test_closing_a_stopped_connection_ends(tmp_path: Path) -> None:
    connection = await connect_sqlite(str(tmp_path / "test.db"))
    connection.stop()
    async with asyncio.timeout(5):
        with pytest.raises(ValueError, match="Connection closed"):
            await connection.close()


async def test_the_engine_uses_it(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("KUBEIQ_DATABASE_URL", f"sqlite+aiosqlite:///{tmp_path}/test.db")
    for cached in (config.get_settings, session.get_engine):
        cached.cache_clear()
    try:
        async with session.get_engine().connect() as connection:
            assert await connection.scalar(text("select 1")) == 1
            raw = await connection.get_raw_connection()
            assert isinstance(raw.driver_connection, SqliteConnection)
        await session.get_engine().dispose()
    finally:
        for cached in (config.get_settings, session.get_engine):
            cached.cache_clear()
