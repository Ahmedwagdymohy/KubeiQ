"""The signed-in user's two-factor sign-in: set up, new backup codes, turn off (ADR 0022)."""

from typing import Annotated

import segno
from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from kubeiq.auth import providers, repository, two_factor
from kubeiq.auth.deps import COOKIE, Principal, SignedInUser, before_two_factor, password_checks
from kubeiq.auth.models import (
    BackupCodes,
    CodeIn,
    PasswordAndCodeIn,
    PasswordIn,
    TwoFactorOut,
    TwoFactorSetup,
)
from kubeiq.db.models import User
from kubeiq.db.session import get_session

router = APIRouter(prefix="/me/two-factor", tags=["me"])

SessionDep = Annotated[AsyncSession, Depends(get_session)]


async def confirm_password(session: AsyncSession, user: User, password: str) -> None:
    """A session alone is not enough for these: it may be someone else's hands on the keyboard."""
    if password_checks.blocked(user.id):
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS, "Too many attempts. Try again in a few minutes."
        )
    if not await providers.check_password(session, user, password):
        password_checks.failed(user.id)
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Current password is wrong")
    password_checks.reset(user.id)


async def use_code(session: AsyncSession, user: User, code: str, action: str) -> str:
    """Use up a code or refuse, recording the refusal. Returns what to note in the activity log."""
    try:
        check = await two_factor.check_code(session, user.id, code)
    except two_factor.LockedError as exc:
        wait = f"{exc.minutes} minute{'' if exc.minutes == 1 else 's'}"
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS, f"Too many wrong codes. Try again in {wait}"
        ) from exc
    if not check.ok:
        await repository.record(
            session,
            user.username,
            action,
            ok=False,
            detail=f"Wrong two-factor code, {check.failures} in a row",
        )
        # The same words for a wrong and an already used code.
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            "This code does not work. Each code works once, so wait for the next one",
        )
    if not check.backup:
        return "two-factor code"
    left = await two_factor.backup_codes_left(session, user.id)
    return f"backup code, {left} left"


async def _owner(session: AsyncSession, principal: Principal) -> User:
    user = await session.get(User, principal.user_id)
    if user is None or not user.types_password:
        provider = user.auth_provider if user else "password"
        message = "This account signs in with the master key"
        if provider == "google":
            message = "You sign in with Google. Turn on 2-Step Verification in your Google account"
        elif provider != "password":
            message = "You sign in with your company account, which has its own second step"
        raise HTTPException(status.HTTP_400_BAD_REQUEST, message)
    return user


@router.get("", response_model=TwoFactorOut)
@before_two_factor
async def get_two_factor(principal: SignedInUser, session: SessionDep) -> TwoFactorOut:
    user = await session.get(User, principal.user_id)
    if user is None or not user.types_password:
        return TwoFactorOut(available=False, enabled=False)
    enabled_at = await two_factor.enabled_at(session, user.id)
    return TwoFactorOut(
        available=True,
        enabled=enabled_at is not None,
        enabled_at=enabled_at,
        backup_codes_left=await two_factor.backup_codes_left(session, user.id),
        required=await two_factor.required(session),
    )


@router.post("/setup", response_model=TwoFactorSetup)
@before_two_factor
async def start_setup(
    body: PasswordIn, principal: SignedInUser, session: SessionDep, response: Response
) -> TwoFactorSetup:
    """A new secret as text and as a QR code. Nothing changes until ``/confirm``."""
    user = await _owner(session, principal)
    await confirm_password(session, user, body.password)
    secret = await two_factor.begin(session, user.id)
    if secret is None:
        raise HTTPException(status.HTTP_409_CONFLICT, "Two-factor sign-in is already on")
    response.headers["Cache-Control"] = "no-store"
    qr = segno.make_qr(two_factor.setup_uri(user.username, secret))
    return TwoFactorSetup(
        secret=secret, qr=["".join("1" if dark else "0" for dark in row) for row in qr.matrix]
    )


@router.post("/confirm", response_model=BackupCodes)
@before_two_factor
async def finish_setup(
    body: CodeIn,
    request: Request,
    principal: SignedInUser,
    session: SessionDep,
    response: Response,
) -> BackupCodes:
    """Turn it on with the app's first code. Returns the backup codes, once."""
    user = await _owner(session, principal)
    sealed = await two_factor.pending(session, user.id)
    if sealed is None:
        raise HTTPException(status.HTTP_409_CONFLICT, "This setup has expired. Start again")
    codes = await two_factor.confirm(
        session, user.id, sealed, body.code, request.cookies.get(COOKIE, "")
    )
    if codes is None:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            "This code does not match. Check that your phone sets its time automatically",
        )
    response.headers["Cache-Control"] = "no-store"
    await repository.record(session, user.username, "auth.two_factor.on")
    return BackupCodes(codes=codes)


async def _enabled_owner(session: AsyncSession, principal: Principal) -> User:
    user = await _owner(session, principal)
    if await two_factor.enabled_at(session, user.id) is None:
        raise HTTPException(status.HTTP_409_CONFLICT, "Two-factor sign-in is not on")
    return user


@router.post("/backup-codes", response_model=BackupCodes)
async def renew_backup_codes(
    body: PasswordAndCodeIn, principal: SignedInUser, session: SessionDep, response: Response
) -> BackupCodes:
    user = await _enabled_owner(session, principal)
    await confirm_password(session, user, body.password)
    await use_code(session, user, body.code, "auth.two_factor.backup_codes")
    codes = await two_factor.new_backup_codes(session, user.id)
    response.headers["Cache-Control"] = "no-store"
    await repository.record(session, user.username, "auth.two_factor.backup_codes")
    return BackupCodes(codes=codes)


@router.post("/off", status_code=status.HTTP_204_NO_CONTENT)
async def turn_off(body: PasswordAndCodeIn, principal: SignedInUser, session: SessionDep) -> None:
    user = await _enabled_owner(session, principal)
    if await two_factor.required(session):
        raise HTTPException(
            status.HTTP_409_CONFLICT, "Your admin requires two-factor sign-in, so it stays on"
        )
    await confirm_password(session, user, body.password)
    await use_code(session, user, body.code, "auth.two_factor.off")
    await two_factor.remove(session, user.id)
    await repository.record(session, user.username, "auth.two_factor.off")
