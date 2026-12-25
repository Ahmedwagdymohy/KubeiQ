"""Deleting activity older than the chosen number of days. For ever is the default."""

import asyncio
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

from loguru import logger
from pydantic import BaseModel, Field
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from kubeiq.auth import plan
from kubeiq.db.models import DEFAULT_ORG, AuditEvent, User
from kubeiq.db.session import get_sessionmaker
from kubeiq.settings import repository
from kubeiq_ee.audit import stream
from kubeiq_ee.audit.background import Loop
from kubeiq_ee.audit.events import RETENTION

KEY = "audit_retention"
EVERY = 3600
BATCH = 500
PAUSE = 0.05  # between batches, so other writers get their turn


class Retention(BaseModel):
    days: int | None = Field(default=None, ge=7, le=3650)  # None: for ever


async def load(session: AsyncSession) -> Retention:
    return Retention(**(await repository.get_value(session, KEY) or {}))


async def _last_sign_ins(session: AsyncSession) -> set[int]:
    """The newest sign-in of every user. Settings, Users shows it, and someone without one is
    listed as invited, so it stays however old it is."""
    query = (
        select(func.max(AuditEvent.id))
        .where(
            AuditEvent.org_id == DEFAULT_ORG,
            AuditEvent.action == "auth.login",
            AuditEvent.ok.is_(True),
            AuditEvent.username.in_(select(User.username)),
        )
        .group_by(AuditEvent.username)
    )
    return set(await session.scalars(query))


async def clean(now: datetime | None = None, stop: Callable[[], bool] = lambda: False) -> int:
    """Delete what is older than the setting, in small batches. Returns how many events went.

    The license and the setting are read again before every batch: when either changes, it stops.
    """
    now = now or datetime.now(UTC)
    deleted = 0
    keep: set[int] | None = None
    while plan.has_feature(RETENTION) and not stop():
        async with get_sessionmaker()() as session:
            days = (await load(session)).days
            if days is None:
                break
            keep = await _last_sign_ins(session) if keep is None else keep
            old = [
                AuditEvent.org_id == DEFAULT_ORG,
                AuditEvent.created_at < now - timedelta(days=days),
                AuditEvent.id.not_in(keep),
            ]
            sent = await stream.delivered_to(session)
            if sent is not None:
                old.append(AuditEvent.id <= sent)
            ids = list(
                await session.scalars(
                    select(AuditEvent.id).where(*old).order_by(AuditEvent.created_at).limit(BATCH)
                )
            )
            if not ids:
                break
            await session.execute(delete(AuditEvent).where(AuditEvent.id.in_(ids)))
            await session.commit()
        deleted += len(ids)
        await asyncio.sleep(PAUSE)
    if deleted:
        logger.info("Deleted {} activity event(s) past their retention", deleted)
    return deleted


def cleaner() -> Loop:
    async def step() -> float:
        await clean(stop=lambda: loop.interrupted)
        return EVERY

    loop = Loop("Deleting old activity", step)
    return loop
