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
from kubeiq.settings import repository as settings

ACCESS_PREFIX = "kiqoat_"  # masked by security/redaction, like every prefix here
REFRESH_PREFIX = "kiqort_"
CODE_PREFIX = "kiqoac_"
SCOPE = "mcp:read"  # the only one: read through MCP
CODE_FOR = timedelta(seconds=60)
ACCESS_FOR = timedelta(hours=1)
CONNECTED_FOR = timedelta(days=90)  # then the person agrees again
MAX_CLIENTS = 500
MAX_PER_USER = 20
UNUSED_CLIENT_FOR = timedelta(days=1)  # a tool nobody connected is forgotten after this
# A registration this young never makes room: a person is on the consent page with it.
KEPT_FOR = timedelta(minutes=10)
MAX_HOSTS = 20
MAX_REDIRECTS = 5
MAX_URI = 2048
MAX_STATE = 1024
_ALPHABET = string.ascii_letters + string.digits
_LENGTH = 43  # base62: 256 bits
_FAMILY = 22  # base62: 130 bits. The part every refresh token of one connection starts with
_TOUCH_EVERY = timedelta(minutes=1)
_LOOPBACK = {"localhost", "127.0.0.1", "::1"}
# Private schemes of desktop tools: the list a new install starts with. An admin edits it in
# Settings. A scheme that is not on the list is refused: one that merely looks like a reversed
# domain could belong to any app installed on the person's machine.
DEFAULT_APP_SCHEMES = (
    "claude",
    "cursor",
    "jetbrains",
    "vscode",
    "vscode-insiders",
    "windsurf",
    "zed",
)
MAX_SCHEMES = 30
_SCHEME = re.compile(r"[a-z][a-z0-9+.-]{1,31}")
# Never an app's own: a browser, or the system, gives these a meaning.
_NOT_AN_APP = frozenset(
    "http https javascript data file blob about vbscript ftp ws wss view-source chrome edge "
    "mailto tel sms intent ms-settings resource filesystem".split()
)
# What a browser and Python agree is a host: no backslash, no "@", no odd characters.
_NETLOC = re.compile(r"([A-Za-z0-9.-]+|\[[0-9A-Fa-f:]+\])(?::(\d{1,5}))?")
_ALLOWED_HOST = re.compile(r"[a-z0-9]([a-z0-9.-]{0,251}[a-z0-9])?(:\d{1,5})?")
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


def _host(netloc: str) -> tuple[str, int | None]:
    """The host and port of an http(s) address, or ValueError."""
    match = _NETLOC.fullmatch(netloc)
    if match is None:
        raise ValueError("A redirect address needs a plain host name")
    port = int(match[2]) if match[2] else None
    if port is not None and not 0 < port < 65536:
        raise ValueError("A redirect address needs a port between 1 and 65535")
    return match[1].strip("[]").lower(), port


def clean_hosts(raw: list[str]) -> list[str]:
    """Host names an admin allows web tools to return to, or ValueError. Exact names: no
    wildcards, no paths. ``host`` means https on the usual port, ``host:port`` another one."""
    hosts: list[str] = []
    for value in raw:
        host = value.strip().lower().removeprefix("https://").rstrip("/")
        if host.split(":")[0] in _LOOPBACK:
            continue  # this machine is always allowed
        if not _ALLOWED_HOST.fullmatch(host) or "." not in host.split(":")[0]:
            raise ValueError(f"{clean(value, 80) or 'This'} is not a host name like claude.ai")
        if host not in hosts:
            hosts.append(host)
    if len(hosts) > MAX_HOSTS:
        raise ValueError(f"At most {MAX_HOSTS} hosts")
    return hosts


def clean_schemes(raw: list[str]) -> list[str]:
    """Schemes of desktop tools an admin allows, or ValueError: ``cursor``, not ``cursor://``."""
    schemes: list[str] = []
    for value in raw:
        scheme = value.strip().lower().removesuffix("//").removesuffix(":")
        if not _SCHEME.fullmatch(scheme) or scheme in _NOT_AN_APP:
            raise ValueError(f"{clean(value, 40) or 'This'} is not the scheme of a desktop app")
        if scheme not in schemes:
            schemes.append(scheme)
    if len(schemes) > MAX_SCHEMES:
        raise ValueError(f"At most {MAX_SCHEMES} schemes")
    return schemes


async def _saved(session: AsyncSession) -> dict[str, list[str]]:
    """What an admin chose: the hosts, and the schemes (the usual tools until they are edited)."""
    value = await settings.get_value(session, settings.MCP_OAUTH_KEY) or {}
    schemes = value.get("app_schemes")
    return {
        "redirect_hosts": [str(host) for host in value.get("redirect_hosts") or []],
        "app_schemes": [str(s) for s in schemes]
        if isinstance(schemes, list)
        else list(DEFAULT_APP_SCHEMES),
    }


async def allowed_hosts(session: AsyncSession) -> frozenset[str]:
    return frozenset((await _saved(session))["redirect_hosts"])


async def allowed_schemes(session: AsyncSession) -> frozenset[str]:
    return frozenset((await _saved(session))["app_schemes"]) - _NOT_AN_APP


async def save_hosts(session: AsyncSession, hosts: list[str]) -> None:
    saved = await _saved(session)
    await settings.put_value(session, settings.MCP_OAUTH_KEY, saved | {"redirect_hosts": hosts})


async def save_schemes(session: AsyncSession, schemes: list[str]) -> None:
    saved = await _saved(session)
    await settings.put_value(session, settings.MCP_OAUTH_KEY, saved | {"app_schemes": schemes})


def check_redirect(
    uri: str,
    hosts: frozenset[str] = frozenset(),
    schemes: frozenset[str] = frozenset(DEFAULT_APP_SCHEMES),
) -> str:
    """The address as it will be compared, or ValueError. This machine (http or https to
    localhost) always; the scheme of a desktop tool only when it is on the admin's list; https
    elsewhere only to a host an admin allowed in Settings. Never a scheme a browser would run."""
    if len(uri) > MAX_URI or not uri.isascii() or any(not 0x20 < ord(c) < 0x7F for c in uri):
        raise ValueError("A redirect address must be plain ASCII, at most 2048 characters")
    if "\\" in uri:  # browsers read it as a slash, Python does not
        raise ValueError("A redirect address must not hold a backslash")
    parts = urlsplit(uri)
    scheme = parts.scheme.lower()
    if parts.fragment or "#" in uri:
        raise ValueError("A redirect address must not have a fragment")
    if "@" in parts.netloc:
        raise ValueError("A redirect address must not hold a user name or password")
    if scheme in ("http", "https"):
        host, port = _host(parts.netloc)
        if host in _LOOPBACK:
            return uri
        if scheme == "http":
            raise ValueError("Plain http is only allowed to this machine (localhost)")
        if (host if port in (None, 443) else f"{host}:{port}") not in hosts:
            raise ValueError(
                f"This KubeiQ does not let tools return to {host}. "
                "An admin can allow it in Settings, API Tokens"
            )
    elif scheme not in schemes or scheme in _NOT_AN_APP:
        raise ValueError(
            f"This KubeiQ does not let tools return to the scheme {clean(scheme, 40) or '(none)'}. "
            "An admin can allow a desktop app in Settings, API Tokens"
        )
    return uri


def stays_here(uri: str) -> bool:
    """Whether the address is on the person's own machine: localhost, or a desktop app."""
    parts = urlsplit(uri)
    if parts.scheme.lower() not in ("http", "https"):
        return True
    try:
        return _host(parts.netloc)[0] in _LOOPBACK
    except ValueError:
        return False


def shown_host(uri: str) -> str:
    """Where a person is sent after agreeing, in words for the consent page."""
    parts = urlsplit(uri)
    if parts.scheme.lower() in ("http", "https"):
        try:
            host, port = _host(parts.netloc)
        except ValueError:
            return "an address KubeiQ cannot read"
        if host in _LOOPBACK:
            return "this computer"
        return host if port is None else f"{host}:{port}"
    return f"the {parts.scheme} app on this computer"


async def register(
    session: AsyncSession, name: str | None, redirect_uris: list[str]
) -> OAuthClient:
    """Anyone may register: it gives nothing until a signed-in person agrees. Bounded in number;
    tools nobody connected are forgotten after a day, and make room first when the list is full,
    so that registering many cannot keep a real tool out for long. One registered in the last
    ``KEPT_FOR`` never makes room: somebody may be reading its consent page. ``OverflowError``
    when nothing older can go."""
    if not 1 <= len(redirect_uris) <= MAX_REDIRECTS:
        raise ValueError(f"Give 1 to {MAX_REDIRECTS} redirect addresses")
    hosts, schemes = await allowed_hosts(session), await allowed_schemes(session)
    uris = [check_redirect(uri, hosts, schemes) for uri in redirect_uris]
    now = datetime.now(UTC)
    connected = select(OAuthGrant.client_id)
    never = (OAuthClient.last_used_at.is_(None), OAuthClient.id.not_in(connected))
    await session.execute(delete(OAuthGrant).where(OAuthGrant.expires_at < now))
    await session.execute(
        delete(OAuthClient).where(OAuthClient.created_at < now - UNUSED_CLIENT_FOR, *never)
    )
    # A tool that was connected once may come back with the same registration for a while.
    await session.execute(
        delete(OAuthClient).where(
            OAuthClient.last_used_at < now - CONNECTED_FOR, OAuthClient.id.not_in(connected)
        )
    )
    await session.execute(delete(OAuthCode).where(OAuthCode.expires_at < now - CODE_FOR))
    # SQLite does not act on ON DELETE CASCADE here: codes of a forgotten tool go by hand.
    await session.execute(
        delete(OAuthCode).where(OAuthCode.client_id.not_in(select(OAuthClient.id)))
    )
    count = int(await session.scalar(select(func.count()).select_from(OAuthClient)) or 0)
    if count >= MAX_CLIENTS:
        oldest = (
            await session.scalars(
                select(OAuthClient.id)
                .where(*never, OAuthClient.created_at < now - KEPT_FOR)
                .order_by(OAuthClient.created_at, OAuthClient.id)
                .limit(count - MAX_CLIENTS + 1)
            )
        ).all()
        if len(oldest) <= count - MAX_CLIENTS:
            await session.commit()
            raise OverflowError("Too many tools are being connected. Try again in a few minutes")
        await session.execute(delete(OAuthCode).where(OAuthCode.client_id.in_(oldest)))
        await session.execute(delete(OAuthClient).where(OAuthClient.id.in_(oldest)))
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
    try:  # again: the allowed hosts and schemes may have changed since it registered
        check_redirect(
            ask.redirect_uri, await allowed_hosts(session), await allowed_schemes(session)
        )
    except ValueError as exc:
        raise RequestError(str(exc)) from None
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


def denied(ask: Ask, issuer: str) -> str | None:
    """Where a no goes. Only to the person's own machine: a website learns nothing from it, and
    gets no visit it could answer with a page of its own."""
    if not stays_here(ask.redirect_uri):
        return None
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
    family = "".join(secrets.choice(_ALPHABET) for _ in range(_FAMILY))
    access, refresh = _new(ACCESS_PREFIX), _new(REFRESH_PREFIX + family)
    session.add(
        OAuthGrant(
            id=grant_id,
            client_id=client.id,
            user_id=user.id,
            client_name=client.name,
            returns_to=shown_host(redirect_uri)[:300],
            access_hash=repository.token_hash(access),
            access_expires_at=now + ACCESS_FOR,
            refresh_hash=repository.token_hash(refresh),
            family_hash=repository.token_hash(family),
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


def _family(refresh: str) -> str | None:
    """The part all refresh tokens of one connection share, which is how any old one is known
    however long ago it was replaced."""
    body = refresh.removeprefix(REFRESH_PREFIX)
    return body[:_FAMILY] if len(body) == _FAMILY + _LENGTH else None


async def renew(session: AsyncSession, refresh: str, client_id: str) -> Tokens:
    """New tokens for a refresh token, which stops working. Any older one that comes back means
    two holders: the connection ends."""
    wrong = OAuthError("invalid_grant", "The connection has ended. Connect the tool again")
    if not refresh.startswith(REFRESH_PREFIX):
        raise wrong
    hashed = repository.token_hash(refresh)
    family = _family(refresh)
    same = (OAuthGrant.refresh_hash == hashed) | (OAuthGrant.previous_refresh_hash == hashed)
    if family is not None:
        same = same | (OAuthGrant.family_hash == repository.token_hash(family))
    found = (
        await session.execute(
            select(OAuthGrant, User).join(User, User.id == OAuthGrant.user_id).where(same)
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
    access, new_refresh = _new(ACCESS_PREFIX), _new(REFRESH_PREFIX + (family or ""))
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


async def everyone(session: AsyncSession) -> list[tuple[OAuthGrant, str]]:
    """Every person's connected tools with the person's name, for admins."""
    rows = await session.execute(
        select(OAuthGrant, User.username)
        .join(User, User.id == OAuthGrant.user_id)
        .where(OAuthGrant.org_id == DEFAULT_ORG, OAuthGrant.expires_at > datetime.now(UTC))
        .order_by(OAuthGrant.created_at.desc())
        .limit(1000)
    )
    return [(grant, username) for grant, username in rows.all()]


async def delete_user_grants(session: AsyncSession, user_id: str) -> None:
    await session.execute(delete(OAuthGrant).where(OAuthGrant.user_id == user_id))
    await session.execute(delete(OAuthCode).where(OAuthCode.user_id == user_id))
    await session.commit()
