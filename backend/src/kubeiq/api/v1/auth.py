"""Sign in with a username and password, or with Google. The built-in admin uses the master key.

Users with two-factor on get a session only after a second step with a code (ADR 0022).
"""

import asyncio
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from fastapi.responses import RedirectResponse
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from kubeiq.api.signin import (
    CODE_PATH,
    after_password,
    after_redirect,
    app_url,
    me_view,
    safe_next,
    setup_view,
    start_session,
)
from kubeiq.api.v1 import oidc
from kubeiq.api.v1.two_factor import confirm_password, use_code
from kubeiq.auth import google, oauth, repository, two_factor
from kubeiq.auth import providers as sign_in_providers
from kubeiq.auth.deps import COOKIE, CurrentUser, before_two_factor, throttle
from kubeiq.auth.master import is_master_key
from kubeiq.auth.models import CodeIn, CodeNeeded, LoginIn, Me, PasswordChangeIn
from kubeiq.auth.passwords import hash_password, verify_password
from kubeiq.core.config import Settings, get_settings
from kubeiq.db.models import User
from kubeiq.db.session import get_session

router = APIRouter(prefix="/auth", tags=["auth"])

SessionDep = Annotated[AsyncSession, Depends(get_session)]
SettingsDep = Annotated[Settings, Depends(get_settings)]


class SignInMethods(BaseModel):
    google: bool
    # The company's identity providers: OpenID Connect (ADR 0039), and an extension's kinds.
    sso: list[sign_in_providers.SignInOption]
    # KubeiQ Cloud: the login page says nothing about a master key. Left out when it is not.
    hosted: Literal[True] | None = None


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
    return await after_password(session, user, request, response, base, master=master)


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
    await start_session(session, user, request, response, base)
    await repository.record(session, user.username, "auth.login", detail=detail)
    return await me_view(session, user.id, user.username, user.effective_role)


@router.get("/providers", response_model=SignInMethods, response_model_exclude_none=True)
async def providers(session: SessionDep) -> SignInMethods:
    """Sign-in options the login page offers (public)."""
    return SignInMethods(
        google=await google.load_config(session) is not None,
        sso=[*await oidc.option(session), *await sign_in_providers.options(session)],
        hosted=True if get_settings().hosted else None,
    )


@router.get("/google/start")
async def google_start(
    request: Request, session: SessionDep, base: SettingsDep, next: str | None = None
) -> RedirectResponse:
    config = await google.load_config(session)
    if config is None:
        return RedirectResponse(app_url(base, "/login?error=google_off"), status.HTTP_303_SEE_OTHER)
    url, sealed = google.start(config, str(request.url_for("google_callback")), safe_next(next))
    response = RedirectResponse(url, status.HTTP_303_SEE_OTHER)
    response.set_cookie(
        google.STATE_COOKIE,
        sealed,
        max_age=oauth.MAX_AGE,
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
        flow = oauth.unseal(request.cookies.get(google.STATE_COOKIE), state)
        redirect_uri = str(request.url_for("google_callback"))
        email = await asyncio.to_thread(google.verified_email, config, code, redirect_uri, flow)
        user = await _google_user(session, email)
    except oauth.SignInError as exc:
        await repository.record(session, "google", "auth.login", ok=False, detail=exc.code)
        response = RedirectResponse(
            app_url(base, f"/login?error={exc.code}"), status.HTTP_303_SEE_OTHER
        )
    else:
        response = await after_redirect(session, user, request, base, flow["next"], "google")
    response.delete_cookie(google.STATE_COOKIE, path="/api/v1/auth/google")
    return response


async def _google_user(session: AsyncSession, email: str) -> User:
    """The user an admin allowed with this email, under Users. Nobody else gets in. An account
    of a company identity provider is not theirs to open: its name may be anyone's email."""
    user = await repository.get_user_by_name(session, email)
    if user is None or user.external:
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
        return setup_view(user.username)
    return await me_view(session, user.user_id, user.username, user.role)


@router.post("/password", status_code=status.HTTP_204_NO_CONTENT)
async def change_password(body: PasswordChangeIn, user: CurrentUser, session: SessionDep) -> None:
    row = await repository.get_user_by_name(session, user.username)
    if row is None or row.password_hash is None:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            "Your password is managed by your company"
            if row and row.external
            else "This account signs in with the master key",
        )
    await confirm_password(session, row, body.current)
    row.password_hash = hash_password(body.new)
    await session.commit()
    await repository.delete_challenges(session, row.id)  # opened with the old password
    await repository.record(session, user.username, "auth.password")
