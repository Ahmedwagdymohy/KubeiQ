"""Two-factor sign-in (ADR 0022): codes from an authenticator app, and one-time backup codes.

TOTP as in RFC 6238 with the values every app supports: SHA-1, 6 digits, 30 seconds. Attempts are
counted in the database before a code is looked at, so neither parallel requests, a new sign-in
nor a restart gives more guesses.
"""

import base64
import hashlib
import hmac
import secrets
import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import quote

from loguru import logger
from sqlalchemy import Executable, delete, func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from kubeiq.auth import repository
from kubeiq.db.models import AuthSession, BackupCode, SignInChallenge, TwoFactor, User
from kubeiq.settings.crypto import SecretError, decrypt, encrypt
from kubeiq.settings.repository import TWO_FACTOR_KEY, get_value

CHALLENGE_COOKIE = "kubeiq_signin"
CHALLENGE_SECONDS = 300
SETUP_WITHIN = timedelta(minutes=15)

STEP_SECONDS = 30
DRIFT_STEPS = 1  # a phone's clock may be this many steps off, either way

MAX_FAILURES = 5
FIRST_LOCK = timedelta(minutes=5)  # doubles with every further wrong code
LONGEST_LOCK = timedelta(hours=1)

BACKUP_CODES = 10
_BACKUP_ALPHABET = "abcdefghjkmnpqrstuvwxyz23456789"  # nothing that reads like something else
_BACKUP_LENGTH = 16  # 79 bits: like API tokens, too many to guess from a plain SHA-256


class LockedError(Exception):
    """Too many wrong codes for this user."""

    def __init__(self, until: datetime) -> None:
        super().__init__("Too many wrong codes")
        self.until = until

    @property
    def minutes(self) -> int:
        return max(1, -(-int((self.until - datetime.now(UTC)).total_seconds()) // 60))


@dataclass(frozen=True)
class Check:
    ok: bool
    backup: bool = False  # a backup code was used up
    failures: int = 0  # wrong codes in a row, this one included


def current_step() -> int:
    return int(time.time()) // STEP_SECONDS


def code_at(secret: str, step: int) -> str:
    """The six digits an authenticator app shows during ``step`` (RFC 4226, section 5.3)."""
    digest = hmac.new(base64.b32decode(secret), step.to_bytes(8, "big"), hashlib.sha1).digest()
    at = digest[-1] & 0x0F
    number = int.from_bytes(digest[at : at + 4], "big") & 0x7FFFFFFF
    return f"{number % 1_000_000:06d}"


def _matching_step(secret: str, code: str) -> int | None:
    """The step this code belongs to, now or within the drift. Every candidate is compared."""
    now, found = current_step(), None
    for step in range(now - DRIFT_STEPS, now + DRIFT_STEPS + 1):
        if hmac.compare_digest(code_at(secret, step).encode(), code.encode()):
            found = step
    return found


def _clean(code: str) -> str:
    return "".join(code.split()).replace("-", "").lower()


async def _changed(session: AsyncSession, statement: Executable) -> int:
    result = await session.execute(statement)
    return int(getattr(result, "rowcount", 0) or 0)


# Setup


def setup_uri(username: str, secret: str) -> str:
    """What the QR code holds: the format authenticator apps read."""
    return f"otpauth://totp/KubeiQ:{quote(username, safe='')}?secret={secret}&issuer=KubeiQ"


async def begin(session: AsyncSession, user_id: str) -> str | None:
    """A new secret that waits for its first code. None when two-factor is already on."""
    secret = base64.b32encode(secrets.token_bytes(20)).decode()
    await session.execute(
        delete(TwoFactor).where(TwoFactor.user_id == user_id, TwoFactor.confirmed_at.is_(None))
    )
    session.add(TwoFactor(user_id=user_id, secret=encrypt(secret)))
    try:
        await session.commit()
    except IntegrityError:  # the row that is left is a confirmed one
        await session.rollback()
        return None
    return secret


async def pending(session: AsyncSession, user_id: str) -> str | None:
    """The encrypted secret of a setup that is still open."""
    return await session.scalar(
        select(TwoFactor.secret).where(
            TwoFactor.user_id == user_id,
            TwoFactor.confirmed_at.is_(None),
            TwoFactor.created_at > datetime.now(UTC) - SETUP_WITHIN,
        )
    )


async def confirm(
    session: AsyncSession, user_id: str, sealed: str, code: str, session_token: str
) -> list[str] | None:
    """Turn two-factor on with the first code. Returns the backup codes, None for a wrong code.

    The user's other sessions end: they were opened with the password alone.
    """
    step = _matching_step(decrypt(sealed), _clean(code))
    if step is None:
        return None
    turned_on = await _changed(
        session,
        update(TwoFactor)
        .where(
            TwoFactor.user_id == user_id,
            TwoFactor.confirmed_at.is_(None),
            TwoFactor.secret == sealed,
        )
        .values(confirmed_at=datetime.now(UTC), last_step=step),
    )
    if not turned_on:
        await session.rollback()
        return None
    codes = await _replace_backup_codes(session, user_id)
    this = repository.token_hash(session_token)
    await session.execute(
        delete(AuthSession).where(AuthSession.user_id == user_id, AuthSession.token_hash != this)
    )
    await session.execute(
        update(AuthSession).where(AuthSession.token_hash == this).values(setup_only=False)
    )
    await session.commit()
    return codes


async def _replace_backup_codes(session: AsyncSession, user_id: str) -> list[str]:
    await session.execute(delete(BackupCode).where(BackupCode.user_id == user_id))
    codes = [
        "".join(secrets.choice(_BACKUP_ALPHABET) for _ in range(_BACKUP_LENGTH))
        for _ in range(BACKUP_CODES)
    ]
    session.add_all(BackupCode(user_id=user_id, code_hash=repository.token_hash(c)) for c in codes)
    return ["-".join(c[i : i + 4] for i in range(0, _BACKUP_LENGTH, 4)) for c in codes]


async def new_backup_codes(session: AsyncSession, user_id: str) -> list[str]:
    """Ten new codes; the old ones stop working."""
    codes = await _replace_backup_codes(session, user_id)
    await session.commit()
    return codes


async def remove(session: AsyncSession, user_id: str) -> None:
    """Turn it off: the secret, the backup codes and any sign-in that waits for a code."""
    for model in (TwoFactor, BackupCode, SignInChallenge):
        await session.execute(delete(model).where(model.user_id == user_id))
    await session.commit()


# State


async def enabled_at(session: AsyncSession, user_id: str) -> datetime | None:
    return await session.scalar(select(TwoFactor.confirmed_at).where(TwoFactor.user_id == user_id))


async def backup_codes_left(session: AsyncSession, user_id: str) -> int:
    query = select(func.count()).select_from(BackupCode).where(BackupCode.user_id == user_id)
    return int(await session.scalar(query) or 0)


async def required(session: AsyncSession) -> bool:
    """Whether an admin requires two-factor of everyone who has a password."""
    return bool((await get_value(session, TWO_FACTOR_KEY) or {}).get("required"))


async def must_set_up(session: AsyncSession, user: User) -> bool:
    return (
        user.password_hash is not None
        and await required(session)
        and await enabled_at(session, user.id) is None
    )


# Checking a code


async def _take_attempt(session: AsyncSession, user_id: str) -> Any | None:
    """Count an attempt as failed before looking at the code; a right one clears the count.

    The update only applies to the count that was read, so parallel guesses each cost one.
    """
    for _ in range(10):
        row = (
            await session.execute(
                select(
                    TwoFactor.secret,
                    TwoFactor.last_step,
                    TwoFactor.failures,
                    TwoFactor.locked_until,
                ).where(TwoFactor.user_id == user_id, TwoFactor.confirmed_at.is_not(None))
            )
        ).one_or_none()
        if row is None:
            return None
        now = datetime.now(UTC)
        if row.locked_until is not None and row.locked_until > now:
            raise LockedError(row.locked_until)
        failures = row.failures + 1
        over = failures - MAX_FAILURES
        lock = min(FIRST_LOCK * 2 ** min(over, 10), LONGEST_LOCK) if over >= 0 else None
        counted = await _changed(
            session,
            update(TwoFactor)
            .where(TwoFactor.user_id == user_id, TwoFactor.failures == row.failures)
            .values(failures=failures, locked_until=now + lock if lock else None),
        )
        await session.commit()
        if counted:
            return row
    raise LockedError(datetime.now(UTC) + timedelta(minutes=1))


async def _use_totp(session: AsyncSession, user_id: str, row: Any, code: str) -> bool:
    try:
        step = _matching_step(decrypt(row.secret), code)
    except SecretError:
        # Never a way in. Backup codes still work, and an admin can reset two-factor.
        logger.error("A two-factor secret cannot be decrypted: the encryption key changed")
        return False
    if step is None:
        return False
    # Only a step after the last used one, decided by the database: no replay, not even at once.
    used = update(TwoFactor).where(
        TwoFactor.user_id == user_id,
        TwoFactor.secret == row.secret,
        TwoFactor.last_step < step,
    )
    return await _changed(session, used.values(last_step=step)) == 1


async def _use_backup(session: AsyncSession, user_id: str, code: str) -> bool:
    given, match = repository.token_hash(code).encode(), None
    stored = select(BackupCode.id, BackupCode.code_hash).where(BackupCode.user_id == user_id)
    for row in (await session.execute(stored)).all():
        if hmac.compare_digest(row.code_hash.encode(), given):
            match = row.id
    if match is None:
        return False
    return await _changed(session, delete(BackupCode).where(BackupCode.id == match)) == 1


async def check_code(session: AsyncSession, user_id: str, code: str) -> Check:
    """Use up a code from the app or a backup code. Raises ``LockedError`` after too many."""
    row = await _take_attempt(session, user_id)
    if row is None:
        return Check(ok=False)
    code = _clean(code)
    backup = len(code) == _BACKUP_LENGTH
    ok = await (
        _use_backup(session, user_id, code) if backup else _use_totp(session, user_id, row, code)
    )
    if ok:
        await session.execute(
            update(TwoFactor)
            .where(TwoFactor.user_id == user_id)
            .values(failures=0, locked_until=None)
        )
    await session.commit()
    return Check(ok=ok, backup=ok and backup, failures=0 if ok else row.failures + 1)


# Between the two steps of a sign-in


async def create_challenge(session: AsyncSession, user_id: str, replaces: str | None) -> str:
    """Remember that this browser passed the first step as this user, for a few minutes."""
    token, now = secrets.token_urlsafe(32), datetime.now(UTC)
    old = SignInChallenge.expires_at <= now
    if replaces:
        old |= SignInChallenge.token_hash == repository.token_hash(replaces)
    await session.execute(delete(SignInChallenge).where(old))
    session.add(
        SignInChallenge(
            token_hash=repository.token_hash(token),
            user_id=user_id,
            expires_at=now + timedelta(seconds=CHALLENGE_SECONDS),
        )
    )
    await session.commit()
    return token


async def challenged_user(session: AsyncSession, token: str) -> User | None:
    query = (
        select(User)
        .join(SignInChallenge, SignInChallenge.user_id == User.id)
        .where(
            SignInChallenge.token_hash == repository.token_hash(token),
            SignInChallenge.expires_at > datetime.now(UTC),
        )
    )
    return (await session.execute(query)).scalar_one_or_none()


async def finish_challenge(session: AsyncSession, token: str) -> bool:
    """Use it up. False when another request already did."""
    done = await _changed(
        session,
        delete(SignInChallenge).where(SignInChallenge.token_hash == repository.token_hash(token)),
    )
    await session.commit()
    return done == 1
