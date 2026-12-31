"""One actor at a time (ADRs 0063 and 0065), also when several copies of the API run.

A lease is a row with a holder and an end. Taking it is one UPDATE that only succeeds when the
lease is free, run out, or already ours; that works the same on SQLite and Postgres. Inside one
process an asyncio lock keeps a request and a loop apart, because they share the holder.
"""

import asyncio
import contextlib
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta

from sqlalchemy import delete, or_, update
from sqlalchemy.exc import IntegrityError

from kubeiq.db.models import CostLease
from kubeiq.db.session import get_sessionmaker

ME = uuid.uuid4().hex  # this process
_local: dict[str, asyncio.Lock] = {}


async def take(name: str, seconds: float, holder: str | None = None) -> bool:
    """Take or renew a lease. False: another copy of KubeiQ holds it."""
    holder = holder or ME
    now = datetime.now(UTC)
    until = now + timedelta(seconds=seconds)
    async with get_sessionmaker()() as session:
        mine = or_(CostLease.until < now, CostLease.holder == holder)
        changed = await session.execute(
            update(CostLease)
            .where(CostLease.name == name, mine)
            .values(holder=holder, until=until)
            .execution_options(synchronize_session=False)
        )
        if changed.rowcount:  # type: ignore[attr-defined]
            await session.commit()
            return True
        session.add(CostLease(name=name, holder=holder, until=until))
        try:
            await session.commit()
        except IntegrityError:
            await session.rollback()
            return False
        return True


async def give_back(name: str, holder: str | None = None) -> None:
    async with get_sessionmaker()() as session:
        await session.execute(
            delete(CostLease).where(CostLease.name == name, CostLease.holder == (holder or ME))
        )
        await session.commit()


async def since(name: str) -> float | None:
    """The seconds since anyone, in any copy of KubeiQ, last called this for ``name``; None the
    first time. Kept next to the leases as a row that is never taken."""
    now = datetime.now(UTC)
    async with get_sessionmaker()() as session:
        row = await session.get(CostLease, name)
        if row is None:
            session.add(CostLease(name=name, holder="-", until=now))
            try:
                await session.commit()
            except IntegrityError:  # another copy wrote it this moment: it counts the time
                await session.rollback()
                return 0.0
            return None
        last = row.until if row.until.tzinfo else row.until.replace(tzinfo=UTC)
        row.until = now
        await session.commit()
        return max((now - last).total_seconds(), 0.0)


async def _renew(name: str, seconds: float) -> None:
    """Keep a lease while its work goes on: a namespace of many workloads on a slow cluster
    takes longer than any fixed time, and a lease that ran out would let a second copy in."""
    while True:
        await asyncio.sleep(seconds / 3)
        with contextlib.suppress(Exception):  # the database is busy: the next round tries again
            await take(name, seconds)


class BusyError(Exception):
    """Something else is working on this right now."""


@asynccontextmanager
async def only(name: str, seconds: float = 120) -> AsyncIterator[None]:
    """Run the block as the only actor on ``name``. Raises ``BusyError`` when there is another."""
    local = _local.setdefault(name, asyncio.Lock())
    if local.locked():
        raise BusyError(name)
    await local.acquire()  # free, so this does not wait: nobody ever queues on it
    try:
        if not await take(name, seconds):
            raise BusyError(name)
        renewing = asyncio.create_task(_renew(name, seconds))
        try:
            yield
        finally:
            renewing.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await renewing
            await give_back(name)
    finally:
        local.release()
        _local.pop(name, None)
