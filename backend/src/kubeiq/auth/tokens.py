"""Personal API tokens (ADR 0018): a user's own key for scripts and AI tools.

A token acts as its user with the access that user has at that moment, and only reads. The
limits are enforced in ``deps.py`` for every route. Shown once; only a hash is stored.
"""

import secrets
import string
import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from kubeiq.auth import mcp_oauth, repository
from kubeiq.db.models import DEFAULT_ORG, ApiToken, User

PREFIX = "kiqpat_"  # recognisable in logs and by secret scanners; masked by security/redaction
LENGTH = 43  # base62: 256 bits, so a plain SHA-256 is enough and guessing is hopeless
MAX_PER_USER = 20
_ALPHABET = string.ascii_letters + string.digits
_TOUCH_EVERY = timedelta(minutes=1)  # last_used_at is written at most this often per token
_RECORD_EVERY = 3600.0


@dataclass(frozen=True)
class TokenRef:
    id: str
    name: str
    kind: str = "token"  # or "connected tool": an OAuth connection of an AI tool (ADR 0054)


def is_token(value: str) -> bool:
    return value.startswith(PREFIX)


def aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=UTC)  # SQLite drops the zone


def expired(token: ApiToken, now: datetime | None = None) -> bool:
    return token.expires_at is not None and aware(token.expires_at) <= (now or datetime.now(UTC))


async def list_tokens(session: AsyncSession, user_id: str) -> list[ApiToken]:
    query = (
        select(ApiToken)
        .where(ApiToken.org_id == DEFAULT_ORG, ApiToken.user_id == user_id)
        .order_by(ApiToken.created_at.desc())
    )
    return list((await session.scalars(query)).all())


async def create(
    session: AsyncSession, user_id: str, name: str, days: int | None
) -> tuple[ApiToken, str]:
    """(the stored token, its value). The value cannot be read again."""
    value = PREFIX + "".join(secrets.choice(_ALPHABET) for _ in range(LENGTH))
    row = ApiToken(
        user_id=user_id,
        name=name,
        token_hash=repository.token_hash(value),
        hint=value[-4:],
        expires_at=datetime.now(UTC) + timedelta(days=days) if days else None,
    )
    session.add(row)
    await session.commit()
    return row, value


async def authenticate(session: AsyncSession, value: str) -> tuple[TokenRef, User] | None:
    """The token and its user, or None when it is unknown, expired or the user is gone."""
    query = (
        select(ApiToken, User)
        .join(User, User.id == ApiToken.user_id)
        .where(ApiToken.token_hash == repository.token_hash(value))
    )
    found = (await session.execute(query)).one_or_none()
    if found is None:
        return None
    token, user = found
    now = datetime.now(UTC)
    if expired(token, now) or repository.access_ended(user):
        return None
    if token.last_used_at is None or now - aware(token.last_used_at) > _TOUCH_EVERY:
        await session.execute(
            update(ApiToken).where(ApiToken.id == token.id).values(last_used_at=now)
        )
        await session.commit()
    return TokenRef(token.id, token.name), user


async def delete_user_tokens(session: AsyncSession, user_id: str) -> None:
    """Everything that acts for the user without them: tokens and connected AI tools."""
    await session.execute(delete(ApiToken).where(ApiToken.user_id == user_id))
    await session.commit()
    await mcp_oauth.delete_user_grants(session, user_id)


_recorded: dict[tuple[str | None, ...], float] = {}


def _first_this_hour(key: tuple[str | None, ...]) -> bool:
    now = time.monotonic()
    if key in _recorded and now - _recorded[key] < _RECORD_EVERY:
        return False
    if len(_recorded) > 5000:
        for old in [k for k, at in _recorded.items() if now - at >= _RECORD_EVERY]:
            del _recorded[old]
    _recorded[key] = now
    return True


async def record_use(
    session: AsyncSession,
    token: TokenRef,
    username: str,
    action: str,
    *,
    target: str | None = None,
    cluster_id: str | None = None,
    namespace: str | None = None,
    detail: str | None = None,
    ok: bool = True,
    every: bool = False,
) -> None:
    """Put a token's use in the activity log without flooding it: the first use of each action
    per cluster and namespace in an hour, unless ``every``. Refusals count once per action,
    because their cluster and namespace are whatever the caller typed."""
    key = (token.id, action, "refused") if not ok else (token.id, action, cluster_id, namespace)
    if not every and not _first_this_hour(key):
        return
    note = f"{token.kind} {token.name}"
    await repository.record(
        session,
        username,
        action,
        target=target,
        cluster_id=cluster_id,
        namespace=namespace,
        detail=f"{detail} ({note})" if detail else note,
        ok=ok,
    )
