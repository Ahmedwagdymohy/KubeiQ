"""Activity events as they leave KubeiQ: one shape for the export and the stream, secrets masked."""

import asyncio
import time
from collections.abc import Callable, Sequence
from datetime import datetime

from pydantic import BaseModel, ConfigDict
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from kubeiq.core.config import get_settings
from kubeiq.db.models import DEFAULT_ORG, AuditEvent, User
from kubeiq.db.session import get_sessionmaker
from kubeiq.security.redaction import MASK, redact

EXPORT = "audit-export"
RETENTION = "audit-retention"
STREAM = "audit-stream"

UNKNOWN_USER = "(unknown user)"


class Event(BaseModel):
    """The field order is the column order of the CSV file."""

    model_config = ConfigDict(frozen=True)

    id: int
    time: datetime
    user: str
    action: str
    ok: bool
    target: str | None = None
    cluster_id: str | None = None
    namespace: str | None = None
    detail: str | None = None


async def known_users(session: AsyncSession) -> set[str]:
    names = await session.scalars(select(User.username).where(User.org_id == DEFAULT_ORG))
    # A refused sign-in at another site is recorded under the name of the way in.
    return {*names, get_settings().admin_username, "google", "oidc", "saml"}


def _target(value: str | None) -> str | None:
    # Each part alone: in "pods/auth-proxy:/etc/hosts" the path is not the value of a secret
    # named "auth-proxy", and an audit log without the path would be worth little.
    return ":".join(redact(part) for part in value.split(":")) if value else value


def outside(row: AuditEvent, known: set[str]) -> Event:
    """The event without anything that could be a secret. Names and cluster ids stay."""
    user, detail = row.username, row.detail
    if row.action == "auth.login" and not row.ok and user not in known:
        user = UNKNOWN_USER  # people type their password into the wrong field
    if detail and not row.ok and (row.target or "").startswith(("secrets/", "secret/")):
        detail = MASK  # the cluster's answer about a Secret can repeat a value from it
    return Event(
        id=row.id,
        time=row.created_at,
        user=user,
        action=row.action,
        ok=row.ok,
        target=_target(row.target),
        cluster_id=row.cluster_id,
        namespace=row.namespace,
        detail=redact(detail) if detail else detail,
    )


async def prepare[T](
    session: AsyncSession, rows: Sequence[AuditEvent], write: Callable[[Event], T]
) -> list[T]:
    """Mask and format a batch in a thread, so a long export never holds up other requests."""
    known = await known_users(session)
    return await asyncio.to_thread(lambda: [write(outside(row, known)) for row in rows])


async def newest_id(session: AsyncSession) -> int:
    query = select(AuditEvent.id).order_by(AuditEvent.id.desc()).limit(1)
    return await session.scalar(query) or 0


# Everyone who is writing to the table right now. The lock is taken before the row gets its number
# and released after the commit is visible.
_WRITERS = text(
    "SELECT virtualtransaction FROM pg_locks WHERE locktype = 'relation' AND granted "
    "AND mode = 'RowExclusiveLock' AND relation = to_regclass('audit_events') "
    "AND database = (SELECT oid FROM pg_database WHERE datname = current_database())"
)


async def settled_id(wait: float = 10) -> int | None:
    """The newest event below which no other can still appear.

    Postgres numbers a row when it is written and shows it when its transaction commits, so event
    8 can be visible before event 7. Whoever reads "after 8" then never sees 7. This waits until
    everyone who was writing when 8 was seen is done. None: someone is still busy, ask again.
    SQLite has one writer at a time, so its numbers appear in order.
    """
    async with get_sessionmaker()() as session:
        head = await newest_id(session)
        if session.get_bind().dialect.name != "postgresql":
            return head
        busy = set(await session.scalars(_WRITERS))
    deadline = time.monotonic() + wait
    while busy:
        if time.monotonic() >= deadline:
            return None
        await asyncio.sleep(0.05)
        async with get_sessionmaker()() as session:
            busy &= set(await session.scalars(_WRITERS))
    return head
