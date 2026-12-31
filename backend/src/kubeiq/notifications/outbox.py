"""Messages that are said once: a finished scan's new findings, a runtime alert.

The alert engine (``engine.py``) compares what is wrong now with a minute ago, which suits a
workload that is failing. A scan that ended has no "still on". Its message waits here until it may
go out: quiet hours end, or a channel that was down answers. It is in the database, so a restart
loses nothing, and the process that marks it as sent is the only one that sends it.
"""

import hashlib
from datetime import UTC, datetime, timedelta

from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from kubeiq.auth import membership
from kubeiq.auth import repository as auth_repository
from kubeiq.db.models import DEFAULT_ORG, AlertOutbox
from kubeiq.notifications import service
from kubeiq.notifications.models import Alert

WAITS = timedelta(hours=24)  # a message that could not go out by then is old news
KEEP = timedelta(days=2)
BATCH = 50  # sent in one round


async def put(
    session: AsyncSession,
    alert: Alert,
    now: datetime | None = None,
    again_after: timedelta | None = None,
) -> bool:
    """Leave a message, in the caller's transaction. A key is said once, or again ``again_after`` it
    was sent. False when it was there already."""
    now = now or datetime.now(UTC)
    key = alert.key
    if len(key) > 255:  # what tells two of them apart is often at the end
        key = f"{key[:190]}:{hashlib.sha256(key.encode()).hexdigest()}"
    row = await session.get(AlertOutbox, (DEFAULT_ORG, key), populate_existing=True)
    if row is None:
        session.add(AlertOutbox(key=key, alert=alert.model_dump(mode="json"), created_at=now))
        return True
    if row.sent_at is None:
        over = now - row.created_at >= WAITS  # it never could go out
    else:
        over = again_after is not None and now - row.sent_at >= again_after
    if again_after is None or not over:
        return False
    row.alert, row.created_at, row.sent_at = alert.model_dump(mode="json"), now, None
    return True


async def recent(session: AsyncSession, rule: str, since: datetime) -> int:
    """How many messages of one rule were left since then."""
    count = await session.scalar(
        select(func.count())
        .select_from(AlertOutbox)
        .where(
            AlertOutbox.org_id == DEFAULT_ORG,
            AlertOutbox.key.startswith(f"{rule}:"),
            AlertOutbox.created_at >= since,
        )
    )
    return int(count or 0)


async def titles(session: AsyncSession, since: datetime) -> list[str]:
    rows = await session.scalars(
        select(AlertOutbox.alert).where(
            AlertOutbox.org_id == DEFAULT_ORG, AlertOutbox.sent_at >= since
        )
    )
    return [str(alert.get("title") or "") for alert in rows.all()]


async def deliver(session: AsyncSession, now: datetime | None = None) -> list[Alert]:
    """Send what is waiting, to the channels its cluster and rule go to. Returns what went out."""
    now = now or datetime.now(UTC)
    await session.execute(delete(AlertOutbox).where(AlertOutbox.created_at < now - KEEP))
    await session.commit()
    rows = await session.scalars(
        select(AlertOutbox)
        .where(
            AlertOutbox.org_id == DEFAULT_ORG,
            AlertOutbox.sent_at.is_(None),
            AlertOutbox.created_at >= now - WAITS,
        )
        .order_by(AlertOutbox.created_at)
    )
    waiting = [(row.key, Alert.model_validate(row.alert)) for row in rows.all()]
    if not waiting:
        return []
    clusters = await auth_repository.project_clusters(session) - await membership.hidden(session)
    sent: list[Alert] = []
    down: set[str] = set()  # channels nothing got through to in this round
    for key, alert in waiting:
        if len(sent) >= BATCH:
            break
        if alert.cluster_id and alert.cluster_id not in clusters:
            continue
        wanted = {channel["id"] for channel in await service.receivers(session, alert, now)}
        if wanted <= down:
            continue  # quiet hours, no channel wants it, or those that do are down
        if not await _mark(session, key, now):
            continue  # another process has it
        if await service.dispatch(session, alert, now):
            sent.append(alert)
        else:
            down |= wanted
            await _mark(session, key, None)
    return sent


async def _mark(session: AsyncSession, key: str, sent_at: datetime | None) -> bool:
    free = AlertOutbox.sent_at.is_(None) if sent_at else AlertOutbox.sent_at.is_not(None)
    done = await session.execute(
        update(AlertOutbox)
        .where(AlertOutbox.org_id == DEFAULT_ORG, AlertOutbox.key == key, free)
        .values(sent_at=sent_at)
        .execution_options(synchronize_session=False)
    )
    await session.commit()
    return bool(getattr(done, "rowcount", 0))
