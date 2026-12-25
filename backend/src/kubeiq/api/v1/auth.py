"""Sign in with a username and password, or with Google. The built-in admin uses the master key.

Users with two-factor on get a session only after a second step with a code (ADR 0022).
"""

import asyncio
from typing import Annotated
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from fastapi.responses import RedirectResponse
from sqlalchemy.ext.asyncio import AsyncSession

from kubeiq.api.v1.two_factor import confirm_password, use_code
from kubeiq.auth import google, repository, two_factor
from kubeiq.auth.deps import COOKIE, CurrentUser, before_two_factor, principal_for, throttle
from kubeiq.auth.master import is_master_key
from kubeiq.auth.models import (
    CodeIn,
    CodeNeeded,
    LoginIn,
    Me,
    PasswordChangeIn,
    ProjectAccess,
    ScopeAccess,
)
from kubeiq.auth.passwords import hash_password, verify_password
from kubeiq.core.config import Settings, get_settings
from kubeiq.db.models import User
from kubeiq.db.session import get_session
from kubeiq.settings.service import changes_enabled

router = APIRouter(prefix="/auth", tags=["auth"])

SessionDep = Annotated[AsyncSession, Depends(get_session)]
SettingsDep = Annotated[Settings, Depends(get_settings)]
CODE_PATH = "/api/v1/auth/login"  # where the browser sends the second step's cookie


async def _me(session: AsyncSession, user_id: str, username: str, role: str) -> Me:
    projects = [
        ProjectAccess(project_id=p.id, project=p.name, role=m.role)
        for m, p in await repository.memberships(session, user_id)
    ]
    row = await session.get(User, user_id)
    grants = (await principal_for(session, row)).access.grants if row else ()
    access = [
        ScopeAccess(
            cluster_id=g.cluster_id,
            namespaces=sorted(g.namespaces) if g.namespaces is not None else None,
            role=g.role,
        )
        for g in grants
    ]
    return Me(
        access=access,
        username=username,
        builtin=row is None or (row.password_hash is None and row.auth_provider == "password"),
        auth_provider="google" if row and row.auth_provider == "google" else "password",
        role=role,
        projects=projects,
        changes_enabled=await changes_enabled(session),
        setup_needed=role == "admin" and not await repository.list_projects(session),
    )


@router.post("/login", response_model=Me | CodeNeeded)
async def login(
    body: LoginIn, request: Request, response: Response, session: SessionDep, base: SettingsDep
) -> Me | CodeNeeded:
    """The first step. 202 when a code is needed: there is no session yet, only a short-lived
    cookie that ``/login/code`` takes together with the code."""
    username = body.username.strip().lower()
    if throttle.blocked(username):
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS, "Too many attempts. Try again in a few minutes."
        )
    user: User | None
    master = username == base.admin_username and is_master_key(body.password)
    if master:
        user = await repository.ensure_admin(session, username)
    else:
        found = await repository.get_user_by_name(session, username)
        user = found if found and verify_password(body.password, found.password_hash) else None
    if user is None:
        throttle.failed(username)
        await repository.record(session, username, "auth.login", ok=False)
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Wrong username or password")

    throttle.reset(username)
    if not master and await _ask_for_code(session, user, request, response):
        response.status_code = status.HTTP_202_ACCEPTED
        return CodeNeeded()
    # The master key is the way back into a locked-out install: never a second step.
    setup_only = not master and await two_factor.must_set_up(session, user)
    await _start_session(session, user, request, response, base, setup_only)
    await repository.record(session, user.username, "auth.login")
    if setup_only:
        return _setup_me(user.username)
    return await _me(session, user.id, user.username, user.role)


def _setup_me(username: str) -> Me:
    """All that someone who must set up two-factor first gets to see."""
    return Me(username=username, role="user", two_factor_setup=True)


async def _ask_for_code(
    session: AsyncSession, user: User, request: Request, response: Response
) -> bool:
    """With two-factor on, hand out the cookie for the second step instead of a session."""
    if await two_factor.enabled_at(session, user.id) is None:
        return False
    token = await two_factor.create_challenge(
        session, user.id, replaces=request.cookies.get(two_factor.CHALLENGE_COOKIE)
    )
    response.set_cookie(
        two_factor.CHALLENGE_COOKIE,
        token,
        max_age=two_factor.CHALLENGE_SECONDS,
        httponly=True,
        samesite="strict",
        secure=request.url.scheme == "https",
        path=CODE_PATH,
    )
    # Someone knows the password. Worth seeing when no sign-in follows.
    await repository.record(session, user.username, "auth.two_factor.asked")
    return True


@router.post("/login/code", response_model=Me)
async def login_code(
    body: CodeIn, request: Request, response: Response, session: SessionDep, base: SettingsDep
) -> Me:
    """The second step. Who signs in comes from the first step's cookie, never from the caller."""
    token = request.cookies.get(two_factor.CHALLENGE_COOKIE)
    start_again = HTTPException(
        status.HTTP_401_UNAUTHORIZED, "This sign-in has expired. Start again with your password"
    )
    user = await two_factor.challenged_user(session, token) if token else None
    if token is None or user is None:
        raise start_again
    detail = await use_code(session, user, body.code, "auth.login")
    if not await two_factor.finish_challenge(session, token):
        raise start_again
    response.delete_cookie(two_factor.CHALLENGE_COOKIE, path=CODE_PATH)
    await _start_session(session, user, request, response, base)
    await repository.record(session, user.username, "auth.login", detail=detail)
    return await _me(session, user.id, user.username, user.role)


async def _start_session(
    session: AsyncSession,
    user: User,
    request: Request,
    response: Response,
    base: Settings,
    setup_only: bool = False,
) -> None:
    token = await repository.create_session(session, user, base.session_days, setup_only)
    response.set_cookie(
        COOKIE,
        token,
        max_age=base.session_days * 86400,
        httponly=True,
        samesite="lax",
        secure=request.url.scheme == "https",
        path="/",
    )


@router.get("/providers")
async def providers(session: SessionDep) -> dict[str, bool]:
    """Sign-in options the login page offers (public)."""
    return {"google": await google.load_config(session) is not None}


def _app(base: Settings, path: str) -> str:
    """A path in the browser app: on the API's origin, or at KUBEIQ_APP_URL in development."""
    return f"{(base.app_url or '').rstrip('/')}{path}"


def _safe_next(path: str | None) -> str:
    return path if path and path.startswith("/") and not path.startswith("//") else "/"


@router.get("/google/start")
async def google_start(
    request: Request, session: SessionDep, base: SettingsDep, next: str | None = None
) -> RedirectResponse:
    config = await google.load_config(session)
    if config is None:
        return RedirectResponse(_app(base, "/login?error=google_off"), status.HTTP_303_SEE_OTHER)
    url, sealed = google.start(config, str(request.url_for("google_callback")), _safe_next(next))
    response = RedirectResponse(url, status.HTTP_303_SEE_OTHER)
    response.set_cookie(
        google.STATE_COOKIE,
        sealed,
        max_age=google.STATE_MAX_AGE,
        httponly=True,
        samesite="lax",  # sent on the top-level return from Google
        secure=request.url.scheme == "https",
        path="/api/v1/auth/google",
    )
    return response


@router.get("/google/callback", name="google_callback")
async def google_callback(
    request: Request,
    session: SessionDep,
    base: SettingsDep,
    code: str | None = None,
    state: str | None = None,
    error: str | None = None,
) -> RedirectResponse:
    """Google sends the browser back here. Sign in the matching user, or explain why not."""
    try:
        config = await google.load_config(session)
        if config is None:
            raise google.GoogleSignInError("google_off")
        if error or not code:
            raise google.GoogleSignInError("cancelled")
        flow = google.unseal(request.cookies.get(google.STATE_COOKIE), state)
        redirect_uri = str(request.url_for("google_callback"))
        email = await asyncio.to_thread(google.verified_email, config, code, redirect_uri, flow)
        user = await _google_user(session, email)
    except google.GoogleSignInError as exc:
        await repository.record(session, "google", "auth.login", ok=False, detail=exc.code)
        response = RedirectResponse(
            _app(base, f"/login?error={exc.code}"), status.HTTP_303_SEE_OTHER
        )
    else:
        response = RedirectResponse(_app(base, flow["next"]), status.HTTP_303_SEE_OTHER)
        # Google checks its own second step. An account that also has a password and turned
        # KubeiQ's on is asked for the code here too, or this would be a way around it.
        if await _ask_for_code(session, user, request, response):
            response.headers["location"] = _app(
                base, f"/login?step=code&next={quote(flow['next'], safe='')}"
            )
        else:
            setup_only = await two_factor.must_set_up(session, user)
            await _start_session(session, user, request, response, base, setup_only)
            await repository.record(session, user.username, "auth.login", detail="google")
    response.delete_cookie(google.STATE_COOKIE, path="/api/v1/auth/google")
    return response


async def _google_user(session: AsyncSession, email: str) -> User:
    """The user an admin allowed with this email, under Users. Nobody else gets in."""
    user = await repository.get_user_by_name(session, email)
    if user is None:
        raise google.GoogleSignInError("not_invited")
    return user


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
async def logout(request: Request, response: Response, session: SessionDep) -> None:
    token = request.cookies.get(COOKIE)
    if token:
        await repository.delete_session(session, token)
    response.delete_cookie(COOKIE, path="/")


@router.get("/me", response_model=Me)
@before_two_factor
async def me(user: CurrentUser, session: SessionDep) -> Me:
    if user.setup_only:
        return _setup_me(user.username)
    return await _me(session, user.user_id, user.username, user.role)


@router.post("/password", status_code=status.HTTP_204_NO_CONTENT)
async def change_password(body: PasswordChangeIn, user: CurrentUser, session: SessionDep) -> None:
    row = await repository.get_user_by_name(session, user.username)
    if row is None or row.password_hash is None:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST, "This account signs in with the master key"
        )
    confirm_password(row, body.current)
    row.password_hash = hash_password(body.new)
    await session.commit()
    await repository.delete_challenges(session, row.id)  # opened with the old password
    await repository.record(session, user.username, "auth.password")
