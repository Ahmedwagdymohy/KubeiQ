"""Sign in with the company's OpenID Connect provider, and its settings (ADR 0039).

The browser goes to the provider and comes back to the callback. What it must remember meanwhile
waits in a sealed, short-lived cookie (``auth/oauth.py``). Nothing the provider or the browser
sends is written to a log: refusals carry fixed sentences.

The cookie, the redirects and ``enter`` are also what an extension's kinds of provider use, so
every such sign-in ends the same way.
"""

from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from fastapi.responses import RedirectResponse
from loguru import logger
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from kubeiq.api.signin import after_redirect, app_url, safe_next
from kubeiq.api.v1.connect import base_url
from kubeiq.auth import oauth, repository
from kubeiq.auth.deps import COOKIE, AdminUser, LoginThrottle, require_admin
from kubeiq.auth.oauth import SignInError
from kubeiq.auth.oidc import accounts, config, outbound, protocol
from kubeiq.auth.oidc.config import NAMES, Kind, Oidc, Provider
from kubeiq.auth.oidc.person import Person
from kubeiq.auth.providers import SignInOption
from kubeiq.core.config import Settings, get_settings
from kubeiq.db.session import get_session

public = APIRouter(prefix="/auth/sso", tags=["auth"])
admin = APIRouter(prefix="/settings/oidc", tags=["settings"], dependencies=[Depends(require_admin)])

SessionDep = Annotated[AsyncSession, Depends(get_session)]
SettingsDep = Annotated[Settings, Depends(get_settings)]

FLOW_COOKIE = "kubeiq_sso"
COOKIE_PATH = "/api/v1/auth/sso"
START_PATH = "/auth/sso/oidc/start"
# Anyone can send answers to these routes, so refusals nobody started are not all recorded.
stray = LoginThrottle(limit=20)
# And anyone can make the callback call the provider or write to the activity log, so one
# address gets ``sso_answers_per_minute`` of those. Opening the sign-in is not counted: it costs
# nothing (the provider's endpoints are remembered, and so is a failure to get them), and behind a
# proxy that hides addresses one visitor must not be able to close the door for everyone.
callers = LoginThrottle(limit=60, window=60)


def _caller(request: Request) -> str:
    return request.client.host if request.client else ""


def hurried(request: Request, base: Settings) -> bool:
    """Whether this address has used up its answers for now."""
    callers.limit = base.sso_answers_per_minute
    return callers.limit > 0 and callers.blocked(_caller(request))


# ---------- What every sign-in at another site shares ----------


def see(base: Settings, path: str) -> RedirectResponse:
    response = RedirectResponse(app_url(base, path), status.HTTP_303_SEE_OTHER)
    response.headers["Cache-Control"] = "no-store"
    return response


def remember(response: Response, request: Request, flow: dict[str, str]) -> None:
    response.set_cookie(
        FLOW_COOKIE,
        oauth.seal(flow),
        max_age=oauth.MAX_AGE,
        httponly=True,
        samesite="lax",  # sent on the top-level return from the provider
        secure=request.url.scheme == "https",
        path=COOKIE_PATH,
    )


def flow_of(flow: dict[str, str], kind: Kind) -> dict[str, str]:
    """The flow, if it was started for this kind of provider."""
    if flow.get("kind") != kind:
        raise SignInError("expired")
    return flow


async def refused(
    session: AsyncSession, base: Settings, kind: Kind, exc: SignInError, link: str = ""
) -> RedirectResponse:
    if exc.code != "expired" or stray.allow(kind):
        await repository.record(session, kind, "auth.login", ok=False, detail=exc.reason)
    where = f"/settings?sso={exc.code}#account" if link else f"/login?error={exc.code}"
    response = see(base, where)
    response.delete_cookie(FLOW_COOKIE, path=COOKIE_PATH)
    return response


async def enter(
    session: AsyncSession,
    request: Request,
    base: Settings,
    provider: Provider,
    person: Person,
    flow: dict[str, str],
) -> RedirectResponse:
    """The provider vouched for this person: sign in the user they are."""
    link = flow.get("link") or None
    if link:  # still the browser of the person who asked to connect
        found = await repository.user_for_token(session, request.cookies.get(COOKIE, ""))
        if found is None or found.id != link:
            raise SignInError("expired")
    user = await accounts.user_for(session, provider, person, link)
    response = await after_redirect(
        session, user, request, base, flow["next"], NAMES[provider.KIND]
    )
    response.headers["Cache-Control"] = "no-store"
    response.delete_cookie(FLOW_COOKIE, path=COOKIE_PATH)
    return response


async def option(session: AsyncSession) -> list[SignInOption]:
    """What the login page offers for OpenID Connect."""
    provider = await config.active(session, Oidc)
    if provider is None:
        return []
    return [SignInOption(id="oidc", label=provider.label, path=START_PATH)]


# ---------- Signing in ----------


@public.get("/oidc/start")
async def start(
    request: Request, session: SessionDep, base: SettingsDep, next: str | None = None
) -> RedirectResponse:
    provider = await config.active(session, Oidc)
    if provider is None:
        return see(base, "/login?error=sso_off")
    flow = oauth.begin(safe_next(next), kind="oidc", link="")
    try:
        url = await outbound.in_thread(protocol.start, provider, flow)
    except SignInError as exc:
        logger.warning("OpenID Connect sign-in cannot start: {}", exc.reason)
        return see(base, f"/login?error={exc.code}")
    response = RedirectResponse(url, status.HTTP_303_SEE_OTHER)
    response.headers["Cache-Control"] = "no-store"
    remember(response, request, flow)
    return response


@public.get("/oidc/callback")
async def callback(
    request: Request,
    session: SessionDep,
    base: SettingsDep,
    code: str | None = None,
    state: str | None = None,
    error: str | None = None,
    iss: str | None = None,
) -> RedirectResponse:
    if hurried(request, base):  # before anything is looked up, recorded or sent to the provider
        response = see(base, "/login?error=slow_down")
        response.delete_cookie(FLOW_COOKIE, path=COOKIE_PATH)
        return response
    flow: dict[str, str] = {}
    counted = False
    try:
        flow = flow_of(oauth.unseal(request.cookies.get(FLOW_COOKIE), state), "oidc")
        provider = await config.active(session, Oidc)
        if provider is None:
            raise SignInError("sso_off")
        if error or not code:
            raise SignInError("cancelled", "The provider did not sign this person in")
        if iss is not None and iss.rstrip("/") != provider.issuer.rstrip("/"):  # RFC 9207
            raise SignInError("failed", "The answer comes from another provider")
        counted = True
        callers.failed(_caller(request))  # it reaches the provider
        person = await outbound.in_thread(protocol.finish, provider, code, flow)
        return await enter(session, request, base, provider, person, flow)
    except SignInError as exc:
        if not counted:
            callers.failed(_caller(request))
        return await refused(session, base, "oidc", exc, flow.get("link", ""))


# ---------- Settings, Sign-In ----------


class OidcOut(BaseModel):
    provider: dict[str, Any]  # everything but the secret
    # Groups at the provider decide who signs in and as what. Otherwise admins allow people by
    # email under Users.
    by_groups: bool


class TestIn(BaseModel):
    settings: dict[str, Any]


class TestOut(BaseModel):
    ok: bool
    message: str


def _unprocessable(message: str) -> HTTPException:
    return HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, message)


def _typed(values: dict[str, Any], saved: Oidc) -> Oidc:
    """What the form holds, as it would be stored. Groups are not set here: they stay as they
    are, or go when the form sends an empty list."""
    try:
        typed = config.parse(Oidc, {k: v for k, v in values.items() if k != "rules"})
    except config.InvalidError as exc:
        raise _unprocessable(str(exc)) from None
    rules = [] if values.get("rules") == [] else saved.rules
    return config.with_saved_secret(typed.model_copy(update={"rules": rules}), saved)


TRUSTS = {
    "email_unstated": "an email the provider does not call verified opens an invitation",
    "email_from_username": "the sign-in name opens an invitation",
}


def _changes(old: Oidc, new: Oidc) -> str:
    """For the activity log: what is different. No secret values."""
    fields = [
        name.replace("_", " ")
        for name in Oidc.model_fields
        if name not in ("enabled", "rules", *TRUSTS) and getattr(old, name) != getattr(new, name)
    ]
    parts = ["on" if new.enabled else "off"]
    for name, what in TRUSTS.items():  # said in full: these decide whose invitation is whose
        if getattr(old, name) != getattr(new, name):
            parts.append(f"{what}: {'on' if getattr(new, name) else 'off'}")
    if fields:
        parts.append(f"changed {', '.join(fields)}")
    if old.rules and not new.rules:
        parts.append("groups removed: people are allowed by email")
    return ", ".join(parts)


def _view(provider: Oidc, request: Request) -> OidcOut:
    return OidcOut(
        provider=config.view(provider, base_url(request)), by_groups=bool(provider.rules)
    )


@admin.get("", response_model=OidcOut)
async def get_oidc(request: Request, session: SessionDep) -> OidcOut:
    return _view(await config.load(session, Oidc), request)


@admin.put("", response_model=OidcOut)
async def put_oidc(
    body: dict[str, Any], request: Request, session: SessionDep, user: AdminUser
) -> OidcOut:
    saved = await config.load(session, Oidc)
    new = _typed(body, saved)
    if new.enabled and (why := new.missing()):
        raise _unprocessable(why)
    if saved.rules and not new.rules:
        await accounts.groups_removed(session)  # committed with the settings
    await config.save(session, new)
    await repository.record(
        session, user.username, "settings.sso", target=NAMES["oidc"], detail=_changes(saved, new)
    )
    return _view(new, request)


@admin.post("/test", response_model=TestOut)
async def test_oidc(body: TestIn, session: SessionDep) -> TestOut:
    """Try the values in the form before they are saved."""
    provider = _typed(body.settings, await config.load(session, Oidc))
    for field, name in provider.NEEDED.items():
        if not getattr(provider, field):
            return TestOut(ok=False, message=f"Add the {name} first")
    try:
        return TestOut(ok=True, message=await outbound.in_thread(protocol.test, provider))
    except SignInError as exc:
        return TestOut(ok=False, message=exc.reason)
