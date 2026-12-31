"""Async engine and session factory."""

import asyncio
import sqlite3
from collections.abc import AsyncIterator
from functools import lru_cache
from typing import Any

import aiosqlite
from sqlalchemy import NullPool
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from kubeiq.core.config import get_settings


class SqliteConnection(aiosqlite.Connection):
    """Can be stopped twice. SQLAlchemy stops a connection whose close was interrupted; the close
    then stops it again and waits for a thread that has already ended, so the server never exits.
    """

    def stop(self) -> asyncio.Future[Any] | None:
        return super().stop() if self._running else None


def connect_sqlite(database: str, **options: Any) -> SqliteConnection:
    connection = SqliteConnection(lambda: sqlite3.connect(database, **options), 64)
    connection._thread.daemon = True  # as SQLAlchemy does for the connections it makes
    return connection


@lru_cache
def get_engine() -> AsyncEngine:
    settings = get_settings()
    url = settings.database_url
    connect_args: dict[str, Any] = {}
    if url.startswith("sqlite"):
        connect_args = {"timeout": 30, "async_creator_fn": connect_sqlite}
    if not settings.database_pool:
        return create_async_engine(url, poolclass=NullPool, connect_args=connect_args)
    return create_async_engine(url, pool_pre_ping=True, connect_args=connect_args)


@lru_cache
def get_sessionmaker() -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(get_engine(), expire_on_commit=False)


async def get_session() -> AsyncIterator[AsyncSession]:
    """FastAPI dependency."""
    async with get_sessionmaker()() as session:
        yield session
