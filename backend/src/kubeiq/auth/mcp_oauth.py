"""KubeiQ as its own small OAuth 2.1 authorization server, for the MCP endpoint only (ADR 0054).

An AI tool registers itself, a signed-in person agrees on a page that names the tool, and the
tool gets a token that reads like a personal API token (ADR 0018) and opens nothing but MCP.
Public clients only: no client secret, PKCE (S256) always. Codes and tokens are random, shown
once and stored as SHA-256 hashes.
"""

import base64
import hashlib
import hmac
import re
import secrets
import string
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from kubeiq.auth import repository
from kubeiq.db.models import DEFAULT_ORG, OAuthClient, OAuthCode, OAuthGrant, User
from kubeiq.security.text import clean

ACCESS_PREFIX = "kiqoat_"  # masked by security/redaction, like every prefix here
REFRESH_PREFIX = "kiqort_"
CODE_PREFIX = "kiqoac_"
SCOPE = "mcp:read"  # the only one: read through MCP
CODE_FOR = timedelta(seconds=60)
ACCESS_FOR = timedelta(hours=1)
CONNECTED_FOR = timedelta(days=90)  # then the person agrees again
MAX_CLIENTS = 500
MAX_PER_USER = 20
UNUSED_CLIENT_FOR = timedelta(days=30)
MAX_REDIRECTS = 5
MAX_URI = 2048
MAX_STATE = 1024
_ALPHABET = string.ascii_letters + string.digits
_LENGTH = 43  # base62: 256 bits
_TOUCH_EVERY = timedelta(minutes=1)
_LOOPBACK = {"localhost", "127.0.0.1", "::1"}
# Private schemes of desktop tools. Anything else that is not https must look like a reversed
# domain (RFC 8252, 7.1), which no browser gives a meaning of its own.
_APP_SCHEMES = {"cursor", "vscode", "vscode-insiders", "windsurf", "zed", "claude", "jetbrains"}
_REVERSED_DOMAIN = re.compile(r"[a-z][a-z0-9-]*(\.[a-z0-9][a-z0-9-]*)+")
_VERIFIER = re.compile(r"[A-Za-z0-9._~-]{43,128}")
_CHALLENGE = re.compile(r"[A-Za-z0-9_-]{43}")


class OAuthError(Exception):
    """An error of the token endpoint, by its RFC 6749 name."""

    def __init__(self, error: str, description: str) -> None:
        super().__init__(description)
        self.error = error
        self.description = description


class RequestError(Exception):
    """Why an authorization request cannot be shown or agreed to. Never sent to a redirect
    address: an address we do not trust gets nothing."""


@dataclass(frozen=True)
class Ask:
    """What a tool asks for at the authorization endpoint."""

    client_id: str
    redirect_uri: str
    response_type: str
    code_challenge: str
    code_challenge_method: str
    state: str | None = None
    resource: str | None = None


@dataclass(frozen=True)
class Tokens:
    access: str
    refresh: str
    expires_in: int


def _new(prefix: str) -> str:
    return prefix + "".join(secrets.choice(_ALPHABET) for _ in range(_LENGTH))


def aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def is_access_token(value: str) -> bool:
    return value.startswith(ACCESS_PREFIX)


def check_redirect(uri: str) -> str:
    """The address as it will be compared, or ValueError. https anywhere, http only to this
    machine, and the private schemes of desktop tools. Never a scheme a browser would run."""
    if len(uri) > MAX_URI or not uri.isascii() or any(not 0x20 < ord(c) < 0x7F for c in uri):
        raise ValueError("A redirect address must be plain ASCII, at most 2048 characters")
    parts = urlsplit(uri)
    scheme = parts.scheme.lower()
    if parts.fragment or "#" in uri:
        raise ValueError("A redirect address must not have a fragment")
    if parts.username or parts.password:
        raise ValueError("A redirect address must not hold a user name or password")
    if scheme == "https":
        if not parts.hostname:
            raise ValueError("A redirect address needs a host")
    elif scheme == "http":
        if parts.hostname not in _LOOPBACK:
            raise ValueError("Plain http is only allowed to this machine (localhost)")
    elif not (scheme in _APP_SCHEMES or _REVERSED_DOMAIN.fullmatch(scheme)):
        raise ValueError(f"The scheme {scheme or '(none)'} is not allowed for a redirect address")
    return uri


def shown_host(uri: str) -> str:
    """Where a person is sent after agreeing, in words for the consent page."""
    parts = urlsplit(uri)
    if parts.scheme in ("http", "https"):
        host = parts.hostname or ""
        if host in _LOOPBACK:
            return "this computer"
        return host if parts.port is None else f"{host}:{parts.port}"
    return f"the {parts.scheme} app on this computer"


async def register(
    session: AsyncSession, name: str | None, redirect_uris: list[str]
) -> OAuthClient:
    """Anyone may register: it gives nothing until a signed-in person agrees. Bounded in number,
    and tools nobody connected are forgotten after a month."""
    if not 1 <= len(redirect_uris) <= MAX_REDIRECTS:
        raise ValueError(f"Give 1 to {MAX_REDIRECTS} redirect addresses")
    uris = [check_redirect(uri) for uri in redirect_uris]
    now = datetime.now(UTC)
    connected = select(OAuthGrant.client_id)
    await session.execute(
        delete(OAuthClient).where(
            OAuthClient.created_at < now - UNUSED_CLIENT_FOR, OAuthClient.id.not_in(connected)
        )
    )
    await session.execute(delete(OAuthCode).where(OAuthCode.expires_at < now - CODE_FOR))
    # SQLite does not act on ON DELETE CASCADE here: codes of a forgotten tool go by hand.
    await session.execute(
        delete(OAuthCode).where(OAuthCode.client_id.not_in(select(OAuthClient.id)))
    )
    count = await session.scalar(select(func.count()).select_from(OAuthClient))
    if int(count or 0) >= MAX_CLIENTS:
        await session.commit()
        raise OverflowError("Too many tools are registered. Try again later")
    row = OAuthClient(name=clean(name or "", 64) or "An MCP client", redirect_uris=uris)
    session.add(row)
    await session.commit()
    return row


async def client_for(session: AsyncSession, ask: Ask, resource_url: str) -> OAuthClient:
    """The registered tool behind a request, after every check that must hold before a person
    is asked anything. Raises RequestError."""
    client = await session.get(OAuthClient, ask.client_id) if ask.client_id else None
    if client is None or client.org_id != DEFAULT_ORG:
        raise RequestError("This tool is not registered with KubeiQ. Connect it again")
    # Exact, as text: no prefix, no pattern, no "same host".
    if ask.redirect_uri not in client.redirect_uris:
        raise RequestError("The return address is not the one this tool registered")
    if ask.response_type != "code":
        raise RequestError("This tool asked for a kind of sign-in KubeiQ does not offer")
    if ask.code_challenge_method != "S256" or not _CHALLENGE.fullmatch(ask.code_challenge):
        raise RequestError("This tool did not protect its request (PKCE with S256 is required)")
    if ask.state is not None and len(ask.state) > MAX_STATE:
        raise RequestError("The request of this tool is too long")
    if ask.resource is not None and ask.resource.rstrip("/") != resource_url.rstrip("/"):
        raise RequestError("This tool asked for access to something that is not this KubeiQ")
    return client


def _with(uri: str, **params: str | None) -> str:
    parts = urlsplit(uri)
    query = [*parse_qsl(parts.query, keep_blank_values=True)]
    query += [(key, value) for key, value in params.items() if value is not None]
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(query), ""))


def denied(ask: Ask, issuer: str) -> str:
    return _with(ask.redirect_uri, error="access_denied", state=ask.state, iss=issuer)


async def approve(
    session: AsyncSession, client: OAuthClient, user: User, ask: Ask, issuer: str
) -> str:
    """The address to send the browser to, with a one-time code. Call after ``client_for``."""
    code = _new(CODE_PREFIX)
    now = datetime.now(UTC)
    session.add(
        OAuthCode(
            code_hash=repository.token_hash(code),
            client_id=client.id,
            user_id=user.id,
            redirect_uri=ask.redirect_uri,
            challenge=ask.code_challenge,
            expires_at=now + CODE_FOR,
        )
    )
    await session.commit()
    return _with(ask.redirect_uri, code=code, state=ask.state, iss=issuer)


def _challenge_of(verifier: str) -> str:
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode()


async def exchange(
    session: AsyncSession, code: str, client_id: str, redirect_uri: str, verifier: str
) -> Tokens:
    """A code for tokens: once, within a minute, by the tool that asked, with the PKCE secret."""
    wrong = OAuthError("invalid_grant", "The code is not valid. Start again")
    row = await session.scalar(
        select(OAuthCode).where(OAuthCode.code_hash == repository.token_hash(code))
    )
    if row is None or not code.startswith(CODE_PREFIX):
        raise wrong
    if row.used_grant_id is not None:
        # A code seen twice was copied somewhere: what it gave ends (OAuth 2.1, 4.1.3).
        await session.execute(delete(OAuthGrant).where(OAuthGrant.id == row.used_grant_id))
        await session.commit()
        raise wrong
    now = datetime.now(UTC)
    if aware(row.expires_at) <= now or row.client_id != client_id:
        raise wrong
    if row.redirect_uri != redirect_uri:
        raise wrong
    if not _VERIFIER.fullmatch(verifier) or not hmac.compare_digest(
        _challenge_of(verifier), row.challenge
    ):
        raise wrong
    user = await session.get(User, row.user_id)
    client = await session.get(OAuthClient, row.client_id)
    if user is None or client is None or repository.access_ended(user):
        raise wrong
    grant_id = str(uuid.uuid4())
    claimed = await session.execute(
        update(OAuthCode)
        .where(OAuthCode.id == row.id, OAuthCode.used_grant_id.is_(None))
        .values(used_grant_id=grant_id)
    )
    if int(getattr(claimed, "rowcount", 0) or 0) != 1:
        await session.rollback()
        raise wrong
    # The oldest connections make room: a tool that reconnects every day must not lock out.
    mine = (
        await session.scalars(
            select(OAuthGrant.id)
            .where(OAuthGrant.user_id == user.id)
            .order_by(OAuthGrant.created_at.desc())
            .offset(MAX_PER_USER - 1)
        )
    ).all()
    if mine:
        await session.execute(delete(OAuthGrant).where(OAuthGrant.id.in_(mine)))
    access, refresh = _new(ACCESS_PREFIX), _new(REFRESH_PREFIX)
    session.add(
        OAuthGrant(
            id=grant_id,
            client_id=client.id,
            user_id=user.id,
            client_name=client.name,
            access_hash=repository.token_hash(access),
            access_expires_at=now + ACCESS_FOR,
            refresh_hash=repository.token_hash(refresh),
            expires_at=now + CONNECTED_FOR,
        )
    )
    client.last_used_at = now
    await session.commit()
    await repository.record(
        session,
        user.username,
        "auth.oauth.connect",
        target=f"tool/{client.name}",
        detail=f"Read-only through MCP, returns to {shown_host(redirect_uri)}",
    )
    return Tokens(access, refresh, int(ACCESS_FOR.total_seconds()))


async def renew(session: AsyncSession, refresh: str, client_id: str) -> Tokens:
    """New tokens for a refresh token, which stops working. An old one that comes back means two
    holders: the connection ends."""
    wrong = OAuthError("invalid_grant", "The connection has ended. Connect the tool again")
    if not refresh.startswith(REFRESH_PREFIX):
        raise wrong
    hashed = repository.token_hash(refresh)
    found = (
        await session.execute(
            select(OAuthGrant, User)
            .join(User, User.id == OAuthGrant.user_id)
            .where(
                (OAuthGrant.refresh_hash == hashed) | (OAuthGrant.previous_refresh_hash == hashed)
            )
        )
    ).first()
    if found is None:
        raise wrong
    grant, user = found
    now = datetime.now(UTC)
    if grant.refresh_hash != hashed:
        await session.delete(grant)
        await session.commit()
        await repository.record(
            session,
            user.username,
            "auth.oauth.revoke",
            target=f"tool/{grant.client_name}",
            detail="Ended by KubeiQ: an old refresh token was used again",
            ok=False,
        )
        raise wrong
    if grant.client_id != client_id or aware(grant.expires_at) <= now:
        raise wrong
    if repository.access_ended(user):
        raise wrong
    access, new_refresh = _new(ACCESS_PREFIX), _new(REFRESH_PREFIX)
    moved = await session.execute(
        update(OAuthGrant)
        .where(OAuthGrant.id == grant.id, OAuthGrant.refresh_hash == hashed)
        .values(
            access_hash=repository.token_hash(access),
            access_expires_at=now + ACCESS_FOR,
            refresh_hash=repository.token_hash(new_refresh),
            previous_refresh_hash=hashed,
        )
    )
    await session.commit()
    if int(getattr(moved, "rowcount", 0) or 0) != 1:
        raise wrong
    return Tokens(access, new_refresh, int(ACCESS_FOR.total_seconds()))


async def authenticate(session: AsyncSession, value: str) -> tuple[OAuthGrant, User] | None:
    """The connection and its user, or None when the token is unknown or over."""
    found = (
        await session.execute(
            select(OAuthGrant, User)
            .join(User, User.id == OAuthGrant.user_id)
            .where(OAuthGrant.access_hash == repository.token_hash(value))
        )
    ).first()
    if found is None:
        return None
    grant, user = found
    now = datetime.now(UTC)
    if aware(grant.access_expires_at) <= now or aware(grant.expires_at) <= now:
        return None
    if repository.access_ended(user):
        return None
    if grant.last_used_at is None or now - aware(grant.last_used_at) > _TOUCH_EVERY:
        await session.execute(
            update(OAuthGrant).where(OAuthGrant.id == grant.id).values(last_used_at=now)
        )
        await session.commit()
    return grant, user


async def revoke_token(session: AsyncSession, value: str) -> None:
    """RFC 7009: either token ends the connection. Unknown ones are not an error."""
    hashed = repository.token_hash(value)
    await session.execute(
        delete(OAuthGrant).where(
            (OAuthGrant.access_hash == hashed) | (OAuthGrant.refresh_hash == hashed)
        )
    )
    await session.commit()


async def connections(session: AsyncSession, user_id: str) -> list[OAuthGrant]:
    rows = await session.scalars(
        select(OAuthGrant)
        .where(OAuthGrant.org_id == DEFAULT_ORG, OAuthGrant.user_id == user_id)
        .order_by(OAuthGrant.created_at.desc())
    )
    return list(rows.all())


async def delete_user_grants(session: AsyncSession, user_id: str) -> None:
    await session.execute(delete(OAuthGrant).where(OAuthGrant.user_id == user_id))
    await session.execute(delete(OAuthCode).where(OAuthCode.user_id == user_id))
    await session.commit()
