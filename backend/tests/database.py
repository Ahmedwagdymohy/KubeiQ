"""Which database a test uses.

SQLite by default: a fresh file per test. With ``KUBEIQ_TEST_DATABASE_URL`` set to a Postgres
address (CI does this), every test gets that database emptied first, so the same suite proves
both engines. Use a scratch database: everything in it is dropped.
"""

import asyncio
import os
from pathlib import Path

POSTGRES_URL = os.environ.get("KUBEIQ_TEST_DATABASE_URL", "")


async def _empty(url: str) -> None:
    import asyncpg

    connection = await asyncpg.connect(url.replace("postgresql+asyncpg://", "postgresql://"))
    try:
        await connection.execute("DROP SCHEMA IF EXISTS public CASCADE; CREATE SCHEMA public;")
    finally:
        await connection.close()


def empty_postgres() -> None:
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        asyncio.run(_empty(POSTGRES_URL))
        return
    # Called from an async test: run on a loop of its own, in a thread.
    import threading

    thread = threading.Thread(target=lambda: asyncio.run(_empty(POSTGRES_URL)))
    thread.start()
    thread.join()


def database_url(file: Path) -> str:
    """The address for one test's database: ``file`` on SQLite, the emptied one on Postgres."""
    if POSTGRES_URL:
        empty_postgres()
        return POSTGRES_URL
    return f"sqlite+aiosqlite:///{file}"
