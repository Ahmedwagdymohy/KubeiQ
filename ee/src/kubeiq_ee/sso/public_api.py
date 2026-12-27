"""Signing in through the company's identity provider, and connecting an account to it.

Nothing the provider or the browser sends is written to a log: refusals carry fixed sentences.
"""

import json
from datetime import UTC, datetime, timedelta
from typing import Annotated, Literal
from urllib.parse import parse_qs

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from fastapi.responses import RedirectResponse
from loguru import logger
from pydantic import BaseModel, Field
from sqlalchemy import delete, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from kubeiq.api.signin import after_password, after_redirect, app_url, safe_next, start_session
from kubeiq.api.v1.two_factor import confirm_password, use_code
from kubeiq.auth import oauth, plan, repository, two_factor
from kubeiq.auth.deps import COOKIE, LoginThrottle, SignedInUser, throttle
from kubeiq.auth.models import NO_CONTROL_CHARACTERS, CodeNeeded, LoginIn, Me
from kubeiq.auth.oauth import SignInError
from kubeiq.auth.tokens import aware
from kubeiq.core.config import Settings, get_settings
from kubeiq.db.models import SignInTicket, User
from kubeiq.db.session import get_session
from kubeiq.settings.crypto import decrypt, encrypt
from kubeiq_ee.sso import accounts, directory, oidc, outbound, saml
from kubeiq_ee.sso.config import FEATURE, NAMES, Kind, Ldap, Oidc, Provider, Saml, active
from kubeiq_ee.sso.person import Person

router = APIRouter(prefix="/auth/sso", tags=["auth"])
connect_router = APIRouter(prefix="/me/sso", tags=["me"])

SessionDep = Annotated[AsyncSession, Depends(get_session)]
SettingsDep = Annotated[Settings, Depends(get_settings)]

FLOW_COOKIE = "kubeiq_sso"
COOKIE_PATH = "/api/v1/auth/sso"
# How long a used answer is remembered. Longer than any sign-in it could belong to.
REMEMBER = timedelta(hours=1)
# To connect an account that has no password here, such as a Google one.
RECENT = timedelta(minutes=10)
MAX_FORM = saml.MAX_BYTES * 2

# Anyone can send answers to these routes, so refusals nobody started are not all recorded.
stray = LoginThrottle(limit=20)

SENTENCES = {
    "no_access": "You are in none of the groups that may use KubeiQ. Ask your admin",
    "name_taken": (
        "A KubeiQ user with your name exists already. Sign in the way you did before and connect "
        "your company account under Settings, Account"
    ),
    "plan_full": "There is no room for another user. Ask your admin",
    "license": "New company sign-ins are off because the license ended. Ask your admin",
    "already_connected": "This company account belongs to another KubeiQ user",
    "unavailable": "The company directory does not answer. Try again in a few minutes",
}


def _see(base: Settings, path: str) -> RedirectResponse:
    response = RedirectResponse(app_url(base, path), status.HTTP_303_SEE_OTHER)
    response.headers["Cache-Control"] = "no-store"
    return response


def _remember(response: Response, request: Request, flow: dict[str, str]) -> None:
    response.set_cookie(
        FLOW_COOKIE,
        oauth.seal(flow),
        max_age=oauth.MAX_AGE,
        httponly=True,
        samesite="lax",  # sent on the top-level return from the provider
        secure=request.url.scheme == "https",
        path=COOKIE_PATH,
    )


async def _leave(
    provider: Oidc | Saml, next_path: str, link: str = ""
) -> tuple[str, dict[str, str]]:
    """The provider's address to send the browser to, and what to remember meanwhile."""
    flow = oauth.begin(next_path, kind=provider.KIND, link=link)
    if isinstance(provider, Oidc):
        return await outbound.in_thread(oidc.start, provider, flow), flow
    flow["request"] = saml.new_request_id()
    return saml.start(provider, flow["request"]), flow


@router.get("/{kind}/start")
async def start(
    kind: Literal["oidc", "saml"],
    request: Request,
    session: SessionDep,
    base: SettingsDep,
    next: str | None = None,
) -> RedirectResponse:
    provider: Oidc | Saml | None = (
        await active(session, Oidc) if kind == "oidc" else await active(session, Saml)
    )
    if provider is None:
        return _see(base, "/login?error=sso_off")
    try:
        url, flow = await _leave(provider, safe_next(next))
    except SignInError as exc:
        logger.warning("{} sign-in cannot start: {}", NAMES[kind], exc.reason)
        return _see(base, f"/login?error={exc.code}")
    response = RedirectResponse(url, status.HTTP_303_SEE_OTHER)
    response.headers["Cache-Control"] = "no-store"
    _remember(response, request, flow)
    return response


async def _refused(
    session: AsyncSession, base: Settings, kind: Kind, exc: SignInError, link: str = ""
) -> RedirectResponse:
    if exc.code != "expired" or stray.allow(kind):
        await repository.record(session, kind, "auth.login", ok=False, detail=exc.reason)
    where = f"/settings?sso={exc.code}#account" if link else f"/login?error={exc.code}"
    response = _see(base, where)
    response.delete_cookie(FLOW_COOKIE, path=COOKIE_PATH)
    return response


async def _enter(
    session: AsyncSession,
    request: Request,
    base: Settings,
    provider: Provider,
    person: Person,
    flow: dict[str, str],
) -> RedirectResponse:
    link = flow.get("link") or None
    if link:  # still the browser of the person who asked to connect
        found = await repository.user_for_token(session, request.cookies.get(COOKIE, ""))
        if found is None or found.id != link:
            raise SignInError("expired")
    user = await accounts.sign_in(session, provider, person, link)
    response = await after_redirect(
        session, user, request, base, flow["next"], NAMES[provider.KIND]
    )
    response.headers["Cache-Control"] = "no-store"
    response.delete_cookie(FLOW_COOKIE, path=COOKIE_PATH)
    return response


@router.get("/oidc/callback")
async def oidc_callback(
    request: Request,
    session: SessionDep,
    base: SettingsDep,
    code: str | None = None,
    state: str | None = None,
    error: str | None = None,
    iss: str | None = None,
) -> RedirectResponse:
    flow: dict[str, str] = {}
    try:
        flow = _flow(oauth.unseal(request.cookies.get(FLOW_COOKIE), state), "oidc")
        provider = await active(session, Oidc)
        if provider is None:
            raise SignInError("sso_off")
        if error or not code:
            raise SignInError("cancelled", "The provider did not sign this person in")
        if iss is not None and iss.rstrip("/") != provider.issuer.rstrip("/"):  # RFC 9207
            raise SignInError("failed", "The answer comes from another provider")
        person = await outbound.in_thread(oidc.finish, provider, code, flow)
        return await _enter(session, request, base, provider, person, flow)
    except SignInError as exc:
        return await _refused(session, base, "oidc", exc, flow.get("link", ""))


def _flow(flow: dict[str, str], kind: Kind) -> dict[str, str]:
    if flow.get("kind") != kind:
        raise SignInError("expired")
    return flow


@router.post("/saml/acs")
async def saml_answer(request: Request, session: SessionDep, base: SettingsDep) -> RedirectResponse:
    """The provider's page posts the response here. The browser sends no cookies along (it is a
    post from another site), so the checked answer waits for the next step, where it does."""
    try:
        provider = await active(session, Saml)
        if provider is None:
            raise SignInError("sso_off")
        answer = await outbound.in_thread(saml.check, provider, await _saml_response(request))
        await _keep(session, answer)
    except SignInError as exc:
        logger.warning("SAML answer refused: {}", exc.reason)
        if stray.allow("acs"):
            await repository.record(session, "saml", "auth.login", ok=False, detail=exc.reason)
        return _see(base, f"/login?error={exc.code}")
    response = RedirectResponse(f"{COOKIE_PATH}/saml/finish", status.HTTP_303_SEE_OTHER)
    response.headers["Cache-Control"] = "no-store"
    return response


async def _saml_response(request: Request) -> str:
    body = b""
    async for chunk in request.stream():
        body += chunk
        if len(body) > MAX_FORM:
            raise SignInError("failed", "The response is too large")
    try:
        found = parse_qs(body.decode("ascii"), max_num_fields=10).get("SAMLResponse", [])
    except ValueError:
        found = []
    if len(found) != 1:
        raise SignInError("failed", "No SAML response was sent")
    return found[0]


async def _keep(session: AsyncSession, answer: saml.Answer) -> None:
    """One answer per request, ever: a second one, or the same one again, is refused."""
    person = answer.person
    now = datetime.now(UTC)
    payload = {
        "issuer": person.issuer,
        "subject": person.subject,
        "names": person.names,
        "groups": sorted(person.groups),
        "until": person.until.isoformat() if person.until else None,
    }
    await session.execute(delete(SignInTicket).where(SignInTicket.expires_at <= now))
    session.add(
        SignInTicket(
            request_hash=repository.token_hash(answer.request_id),
            payload=encrypt(json.dumps(payload)),
            expires_at=now + REMEMBER,
        )
    )
    try:
        await session.commit()
    except IntegrityError:
        await session.rollback()
        raise SignInError("expired", "This answer was used already") from None


async def _take(session: AsyncSession, request_id: str) -> Person:
    """The answer to the request this browser started, once."""
    key = repository.token_hash(request_id)
    row = await session.get(SignInTicket, key)
    sealed = row.payload if row else None
    taken = await session.execute(
        update(SignInTicket)
        .where(SignInTicket.request_hash == key, SignInTicket.payload.is_not(None))
        .values(payload=None)
    )
    await session.commit()
    if sealed is None or getattr(taken, "rowcount", 0) != 1:
        raise SignInError("expired")
    saved = json.loads(decrypt(sealed))
    return Person(
        kind="saml",
        issuer=saved["issuer"],
        subject=saved["subject"],
        names=tuple(saved["names"]),
        groups=frozenset(saved["groups"]),
        until=datetime.fromisoformat(saved["until"]) if saved["until"] else None,
    )


@router.get("/saml/finish")
async def saml_finish(request: Request, session: SessionDep, base: SettingsDep) -> RedirectResponse:
    """Sign in the browser that started the request the answer belongs to."""
    flow: dict[str, str] = {}
    try:
        flow = _flow(oauth.open_flow(request.cookies.get(FLOW_COOKIE)), "saml")
        provider = await active(session, Saml)
        if provider is None:
            raise SignInError("sso_off")
        person = await _take(session, flow["request"])
        return await _enter(session, request, base, provider, person, flow)
    except SignInError as exc:
        return await _refused(session, base, "saml", exc, flow.get("link", ""))


# ---------- LDAP: a form instead of another site ----------


async def _directory_person(
    session: AsyncSession, provider: Ldap, username: str, password: str
) -> Person:
    """Check a directory password, with the limits every sign-in has. ``HTTPException`` when it
    does not work."""
    name = username.strip().lower()
    too_many = HTTPException(
        status.HTTP_429_TOO_MANY_REQUESTS, "Too many attempts. Try again in a few minutes."
    )
    if throttle.blocked(name):
        raise too_many
    try:
        person = await outbound.in_thread(
            directory.sign_in,
            provider,
            username.strip(),
            password,
            lambda subject: not throttle.blocked(f"ldap:{subject}"),
        )
    except directory.TooManyError:
        raise too_many from None
    except directory.WrongPasswordError as exc:
        throttle.failed(name)
        if exc.subject:
            throttle.failed(f"ldap:{exc.subject}")
        await repository.record(session, name[:254], "auth.login", ok=False, detail="LDAP")
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Wrong username or password") from None
    except SignInError as exc:
        await repository.record(session, name[:254], "auth.login", ok=False, detail=exc.reason)
        raise _http(exc) from None
    throttle.reset(name)
    throttle.reset(f"ldap:{person.subject}")
    return person


def _http(exc: SignInError) -> HTTPException:
    code = (
        status.HTTP_503_SERVICE_UNAVAILABLE
        if exc.code == "unavailable"
        else status.HTTP_403_FORBIDDEN
    )
    return HTTPException(code, SENTENCES.get(exc.code, "The company sign-in did not work"))


async def _directory_user(
    session: AsyncSession, provider: Ldap, name: str, person: Person, link: str | None
) -> User:
    try:
        return await accounts.sign_in(session, provider, person, link)
    except SignInError as exc:
        await repository.record(
            session, name.strip().lower()[:254], "auth.login", ok=False, detail=exc.reason
        )
        raise _http(exc) from None


@router.post("/ldap/login", response_model=Me | CodeNeeded)
async def ldap_login(
    body: LoginIn, request: Request, response: Response, session: SessionDep, base: SettingsDep
) -> Me | CodeNeeded:
    """Like ``/auth/login``, with the directory's password. The directory has no second step of
    its own here, so KubeiQ's applies (ADR 0022)."""
    provider = await active(session, Ldap)
    if provider is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Company sign-in is turned off")
    person = await _directory_person(session, provider, body.username, body.password)
    user = await _directory_user(session, provider, body.username, person, None)
    return await after_password(session, user, request, response, base, detail="LDAP")


# ---------- Connecting an account someone already has ----------


class ConnectIn(BaseModel):
    """Proof that it is the account's owner, and for LDAP who they are in the directory."""

    password: str = Field(default="", max_length=256)
    code: str = Field(default="", max_length=64)
    directory_username: str = Field(default="", max_length=254, pattern=NO_CONTROL_CHARACTERS)
    directory_password: str = Field(default="", max_length=256)


class ConnectOut(BaseModel):
    url: str | None  # where to continue; None when it is done


async def _just_signed_in(session: AsyncSession, request: Request) -> bool:
    found = await repository.session_for_token(session, request.cookies.get(COOKIE, ""))
    return found is not None and datetime.now(UTC) - aware(found[0].created_at) <= RECENT


@connect_router.post("/{kind}/connect", response_model=ConnectOut)
async def connect(
    kind: Kind,
    body: ConnectIn,
    principal: SignedInUser,
    request: Request,
    response: Response,
    session: SessionDep,
    base: SettingsDep,
) -> ConnectOut:
    """Use the company account from now on. Needs the account's own password and code, or a
    sign-in just now where it has none, so an open browser is not enough to take it over."""
    if not plan.has_feature(FEATURE):
        raise HTTPException(status.HTTP_402_PAYMENT_REQUIRED, SENTENCES["license"])
    provider = {
        "oidc": await active(session, Oidc),
        "saml": await active(session, Saml),
        "ldap": await active(session, Ldap),
    }[kind]
    user = await session.get(User, principal.user_id)
    if provider is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Company sign-in is turned off")
    if user is None or not accounts.can_connect(user):
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST, "The admin account keeps signing in with the master key"
        )
    if user.types_password:
        await confirm_password(session, user, body.password)
        if await two_factor.enabled_at(session, user.id) is not None:
            await use_code(session, user, body.code, "auth.sso.connect")
    elif not await _just_signed_in(session, request):
        raise HTTPException(
            status.HTTP_403_FORBIDDEN,
            "To make sure it is you, sign out, sign in again and connect within 10 minutes",
        )
    if isinstance(provider, Ldap):
        name = body.directory_username
        person = await _directory_person(session, provider, name, body.directory_password)
        user = await _directory_user(session, provider, name, person, user.id)
        await start_session(session, user, request, response, base)  # the old ones ended
        return ConnectOut(url=None)
    assert isinstance(provider, Oidc | Saml)  # noqa: S101 - for the type checker
    try:
        url, flow = await _leave(provider, "/settings?sso=connected#account", link=user.id)
    except SignInError as exc:
        raise _http(exc) from None
    _remember(response, request, flow)
    return ConnectOut(url=url)
