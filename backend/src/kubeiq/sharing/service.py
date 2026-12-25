"""Public links to a report: made by somebody who may read it, opened by anybody who has one.

A link stands on its creator's access. Opening it asks every time whether links are allowed at
all, whether it has expired, and whether its creator may still read the investigation. Whatever
the reason, a link that does not work is None here and one and the same answer outside.
"""

import re
import secrets
import time
from collections import Counter
from collections.abc import Iterable
from datetime import UTC, datetime, timedelta

from sqlalchemy import CursorResult, delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from kubeiq.auth.deps import principal_for
from kubeiq.auth.repository import access_ended, token_hash
from kubeiq.db.models import DEFAULT_ORG, ReportShare, User
from kubeiq.settings.service import sharing_enabled
from kubeiq.sharing.models import OpenedReport, SharedReport, ShareIn, ShareOut

PREFIX = "kiqshr_"  # recognisable in logs and by secret scanners; masked by security/redaction
MAX_PER_USER = 50
_TOKEN = re.compile(rf"{PREFIX}[A-Za-z0-9_-]{{43}}")  # 256 random bits, so a plain hash is enough
_TOUCH_EVERY = timedelta(minutes=1)
_CHUNK = 400


class Limiter:
    """Calls per minute from people nobody vouches for: each address, and all of them together.
    Per process. Its memory is bounded whatever addresses the callers claim to have."""

    def __init__(self, each: int, everyone: int) -> None:
        self.each, self.everyone = each, everyone
        self._minute = -1
        self._calls: Counter[str] = Counter()
        self._total = 0

    def allow(self, address: str) -> bool:
        minute = int(time.monotonic() // 60)
        if minute != self._minute:
            self._minute, self._total = minute, 0
            self._calls.clear()
        if self._total >= self.everyone or self._calls[address] >= self.each:
            return False
        self._total += 1
        self._calls[address] += 1
        return True


opens = Limiter(each=60, everyone=1200)


async def create(
    session: AsyncSession,
    owner: User,
    cluster_id: str,
    namespace: str | None,
    investigation_id: str,
    body: ShareIn,
    report: SharedReport,
) -> tuple[ReportShare, str]:
    """(the stored link, its token). The token cannot be read again."""
    token = PREFIX + secrets.token_urlsafe(32)
    now = datetime.now(UTC)
    row = ReportShare(
        user_id=owner.id,
        cluster_id=cluster_id,
        namespace=namespace,
        investigation_id=investigation_id,
        incident_id=body.incident_id,
        title=report.title[:255],
        token_hash=token_hash(token),
        report=report.model_dump(mode="json"),
        created_at=now,
        expires_at=now + timedelta(days=body.days),
    )
    session.add(row)
    await session.commit()
    return row, token


def to_out(row: ReportShare, creator: User, works: bool) -> ShareOut:
    return ShareOut(
        id=row.id,
        title=row.title,
        investigation_id=row.investigation_id,
        incident_id=row.incident_id,
        created_by=creator.username,
        created_at=row.created_at,
        expires_at=row.expires_at,
        last_opened_at=row.last_opened_at,
        works=works,
    )


async def list_links(
    session: AsyncSession, user_id: str | None = None
) -> list[tuple[ReportShare, User]]:
    """The links that have not expired, newest first. ``user_id=None``: everybody's."""
    query = (
        select(ReportShare, User)
        .join(User, User.id == ReportShare.user_id)
        .where(ReportShare.org_id == DEFAULT_ORG, ReportShare.expires_at > datetime.now(UTC))
        .order_by(ReportShare.created_at.desc())
    )
    if user_id is not None:
        query = query.where(ReportShare.user_id == user_id)
    return [(share, user) for share, user in (await session.execute(query)).all()]


async def stands(session: AsyncSession, share: ReportShare, creator: User) -> bool:
    """Whether its creator may read the investigation now, not when the link was made. A company
    account counts only while its identity provider vouches for it, as for API tokens."""
    if access_ended(creator):
        return False
    access = (await principal_for(session, creator)).access
    return access.can("investigate", share.cluster_id, share.namespace)


async def open_link(session: AsyncSession, token: str) -> OpenedReport | None:
    if not _TOKEN.fullmatch(token) or not await sharing_enabled(session):
        return None
    now = datetime.now(UTC)
    found = (
        await session.execute(
            select(ReportShare, User)
            .join(User, User.id == ReportShare.user_id)
            .where(ReportShare.token_hash == token_hash(token), ReportShare.expires_at > now)
        )
    ).one_or_none()
    if found is None:
        return None
    share, creator = found
    if not await stands(session, share, creator):
        return None
    report = OpenedReport(**share.report, expires_at=share.expires_at)
    if share.last_opened_at is None or now - share.last_opened_at > _TOUCH_EVERY:
        await session.execute(
            update(ReportShare).where(ReportShare.id == share.id).values(last_opened_at=now)
        )
        await session.commit()
    return report


async def forget_expired(session: AsyncSession) -> None:
    """The copies behind links that have expired. They stopped opening before this."""
    await session.execute(delete(ReportShare).where(ReportShare.expires_at <= datetime.now(UTC)))
    await session.commit()


async def forget_user(session: AsyncSession, user_id: str) -> None:
    await session.execute(delete(ReportShare).where(ReportShare.user_id == user_id))
    await session.commit()


async def forget_clusters(session: AsyncSession, cluster_ids: Iterable[str]) -> None:
    """These clusters were removed from KubeiQ, and with them what was shared about them."""
    ids = sorted(cluster_ids)
    for start in range(0, len(ids), _CHUNK):
        part = ids[start : start + _CHUNK]
        await session.execute(delete(ReportShare).where(ReportShare.cluster_id.in_(part)))
    await session.commit()


async def forget_unlisted(session: AsyncSession, listed: set[str]) -> None:
    """Every cluster but these was removed from KubeiQ."""
    have = await session.scalars(select(ReportShare.cluster_id).distinct())
    await forget_clusters(session, set(have.all()) - listed)


async def forget_all(session: AsyncSession) -> int:
    """How many links stopped working."""
    working = len(await list_links(session))
    result = await session.execute(delete(ReportShare))
    assert isinstance(result, CursorResult)  # noqa: S101 - for the type checker
    await session.commit()
    return working
