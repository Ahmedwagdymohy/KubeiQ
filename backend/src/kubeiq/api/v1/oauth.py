"""OAuth for the MCP endpoint (ADR 0054): metadata, registration of AI tools, the consent of a
signed-in person, tokens, and a person's connected tools.

Four doors without a sign-in: metadata (public facts), registration (gives nothing until someone
agrees), the token endpoint (needs a one-time code and its PKCE secret, or a refresh token) and
revocation (needs the token itself). Agreeing needs a person's session: never a token. An admin
also proves again who they are, because their yes gives the most; one who cannot (no password
in KubeiQ) is refused.
"""

from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Form, HTTPException, Query, Request, Response, status
from fastapi.responses import JSONResponse
from mcp.shared.auth import OAuthMetadata, OAuthToken, ProtectedResourceMetadata
from pydantic import AnyHttpUrl, BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncSession

from kubeiq.api.v1.connect import base_url
from kubeiq.api.v1.two_factor import confirm_password, use_code
from kubeiq.auth import mcp_oauth, repository, two_factor
from kubeiq.auth.deps import (
    AdminUser,
    LoginThrottle,
    Principal,
    SignedInUser,
    password_checks,
)
from kubeiq.auth.master import is_master_key
from kubeiq.auth.mcp_oauth import Ask, OAuthError, RequestError
from kubeiq.core.config import get_settings
from kubeiq.core.times import UtcDatetime
from kubeiq.db.models import DEFAULT_ORG, OAuthGrant, User
from kubeiq.db.session import get_session

MCP_PATH = "/api/v1/mcp"
ISSUER_PATH = "/api/v1/oauth"
RESOURCE_PATH = f"{ISSUER_PATH}/resource"
_NO_STORE = {"Cache-Control": "no-store", "Pragma": "no-cache"}

public = APIRouter(prefix="/oauth", tags=["oauth"])
consent = APIRouter(prefix="/oauth", tags=["oauth"])
connections = APIRouter(prefix="/me/connections", tags=["me"])
admin = APIRouter(prefix="/settings/connected-tools", tags=["settings"])
# The addresses RFC 9728 and RFC 8414 name, at the root of the site (main.py mounts it there).
well_known = APIRouter(prefix="/.well-known", include_in_schema=False)

SessionDep = Annotated[AsyncSession, Depends(get_session)]
registrations = LoginThrottle(limit=10, window=3600)  # per address
exchanges = LoginThrottle(limit=60, window=60)  # per address
# An admin who types no password into KubeiQ (Google, single sign-on) has nothing to prove
# with here: their yes is refused.
NO_PROOF = (
    "Admins who sign in with Google or a company account cannot allow a tool. "
    "An admin with a password, or the master key, can"
)


def enabled() -> None:
    if not get_settings().mcp_oauth:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Not found")


def issuer(request: Request) -> str:
    return f"{base_url(request)}{ISSUER_PATH}"


def resource(request: Request) -> str:
    return f"{base_url(request)}{MCP_PATH}"


def challenge(request: Request, error: str | None = None) -> str:
    """The ``WWW-Authenticate`` value that tells an MCP client where to start (RFC 9728)."""
    if not get_settings().mcp_oauth:
        return "Bearer"
    parts = [f'error="{error}"'] if error else []
    parts.append(f'resource_metadata="{base_url(request)}{RESOURCE_PATH}"')
    return "Bearer " + ", ".join(parts)


def _address(request: Request) -> str:
    return request.client.host if request.client else "unknown"


def _resource_metadata(request: Request) -> dict[str, Any]:
    return ProtectedResourceMetadata(
        resource=AnyHttpUrl(resource(request)),
        authorization_servers=[AnyHttpUrl(issuer(request))],
        scopes_supported=[mcp_oauth.SCOPE],
        resource_name="KubeiQ",
    ).model_dump(mode="json", exclude_none=True)


def _server_metadata(request: Request) -> dict[str, Any]:
    base = issuer(request)
    app = (get_settings().app_url or base_url(request)).rstrip("/")
    return OAuthMetadata(
        issuer=AnyHttpUrl(base),
        authorization_endpoint=AnyHttpUrl(f"{app}/oauth/authorize"),
        token_endpoint=AnyHttpUrl(f"{base}/token"),
        registration_endpoint=AnyHttpUrl(f"{base}/register"),
        revocation_endpoint=AnyHttpUrl(f"{base}/revoke"),
        scopes_supported=[mcp_oauth.SCOPE],
        response_types_supported=["code"],
        grant_types_supported=["authorization_code", "refresh_token"],
        token_endpoint_auth_methods_supported=["none"],
        revocation_endpoint_auth_methods_supported=["none"],
        code_challenge_methods_supported=["S256"],
        authorization_response_iss_parameter_supported=True,
    ).model_dump(mode="json", exclude_none=True)


def _uncached(response: Response) -> None:
    """These answers name this KubeiQ by the address the request came to. A cache in between
    must never hand one caller's answer to another."""
    response.headers.update(_NO_STORE)


_METADATA = [Depends(enabled), Depends(_uncached)]


@public.get("/resource", dependencies=_METADATA)
async def resource_metadata(request: Request) -> dict[str, Any]:
    return _resource_metadata(request)


@public.get("/.well-known/oauth-authorization-server", dependencies=_METADATA)
@public.get("/.well-known/openid-configuration", dependencies=_METADATA)
async def server_metadata(request: Request) -> dict[str, Any]:
    return _server_metadata(request)


@well_known.get("/oauth-protected-resource", dependencies=_METADATA)
@well_known.get(f"/oauth-protected-resource{MCP_PATH}", dependencies=_METADATA)
async def root_resource_metadata(request: Request) -> dict[str, Any]:
    return _resource_metadata(request)


@well_known.get("/oauth-authorization-server", dependencies=_METADATA)
@well_known.get(f"/oauth-authorization-server{ISSUER_PATH}", dependencies=_METADATA)
@well_known.get(f"/openid-configuration{ISSUER_PATH}", dependencies=_METADATA)
async def root_server_metadata(request: Request) -> dict[str, Any]:
    return _server_metadata(request)


class ClientIn(BaseModel):
    """RFC 7591, the part KubeiQ uses. Everything else a tool sends is ignored."""

    model_config = ConfigDict(extra="ignore")

    redirect_uris: list[str] = Field(min_length=1, max_length=mcp_oauth.MAX_REDIRECTS)
    client_name: str | None = Field(default=None, max_length=200)


def _problem(code: int, error: str, description: str) -> JSONResponse:
    body = {"error": error, "error_description": description}
    return JSONResponse(body, status_code=code, headers=_NO_STORE)


@public.post("/register", status_code=status.HTTP_201_CREATED, dependencies=[Depends(enabled)])
async def register(body: ClientIn, request: Request, session: SessionDep) -> JSONResponse:
    """Dynamic client registration. A registered tool can only ask: a person has to agree."""
    if not registrations.allow(_address(request)):
        return _problem(429, "too_many_requests", "Too many registrations. Try again later")
    try:
        client = await mcp_oauth.register(session, body.client_name, body.redirect_uris)
    except OverflowError as exc:
        return _problem(429, "too_many_requests", str(exc))
    except ValueError as exc:
        return _problem(400, "invalid_redirect_uri", str(exc))
    return JSONResponse(
        {
            "client_id": client.id,
            "client_name": client.name,
            "redirect_uris": client.redirect_uris,
            "grant_types": ["authorization_code", "refresh_token"],
            "response_types": ["code"],
            "token_endpoint_auth_method": "none",
            "scope": mcp_oauth.SCOPE,
            "client_id_issued_at": int(mcp_oauth.aware(client.created_at).timestamp()),
        },
        status_code=status.HTTP_201_CREATED,
        headers=_NO_STORE,
    )


@public.post("/token", dependencies=[Depends(enabled)])
async def token(
    request: Request,
    session: SessionDep,
    grant_type: Annotated[str, Form(max_length=64)] = "",
    client_id: Annotated[str, Form(max_length=64)] = "",
    code: Annotated[str, Form(max_length=128)] = "",
    redirect_uri: Annotated[str, Form(max_length=mcp_oauth.MAX_URI)] = "",
    code_verifier: Annotated[str, Form(max_length=128)] = "",
    refresh_token: Annotated[str, Form(max_length=128)] = "",
    resource: Annotated[str | None, Form(max_length=mcp_oauth.MAX_URI)] = None,
) -> JSONResponse:
    if not exchanges.allow(_address(request)):
        return _problem(429, "too_many_requests", "Too many requests. Slow down")
    mine = f"{base_url(request)}{MCP_PATH}"
    if resource is not None and resource.rstrip("/") != mine:
        return _problem(400, "invalid_target", "This is not the address of this KubeiQ's MCP")
    try:
        if grant_type == "authorization_code":
            made = await mcp_oauth.exchange(session, code, client_id, redirect_uri, code_verifier)
        elif grant_type == "refresh_token":
            made = await mcp_oauth.renew(session, refresh_token, client_id)
        else:
            raise OAuthError("unsupported_grant_type", "Use authorization_code or refresh_token")
    except OAuthError as exc:
        return _problem(400, exc.error, exc.description)
    answer = OAuthToken(
        access_token=made.access,
        expires_in=made.expires_in,
        refresh_token=made.refresh,
        scope=mcp_oauth.SCOPE,
    )
    return JSONResponse(answer.model_dump(mode="json"), headers=_NO_STORE)


@public.post("/revoke", dependencies=[Depends(enabled)])
async def revoke(
    request: Request, session: SessionDep, token: Annotated[str, Form(max_length=128)] = ""
) -> JSONResponse:
    """RFC 7009: whoever holds a token may end it. The answer is the same for unknown ones."""
    if not exchanges.allow(_address(request)):
        return _problem(429, "too_many_requests", "Too many requests. Slow down")
    if token:
        await mcp_oauth.revoke_token(session, token)
    return JSONResponse({}, headers=_NO_STORE)


class AskIn(BaseModel):
    """What the consent page read from its own address."""

    model_config = ConfigDict(extra="ignore")

    client_id: str = Field(max_length=64)
    redirect_uri: str = Field(max_length=mcp_oauth.MAX_URI)
    response_type: str = Field(default="", max_length=32)
    code_challenge: str = Field(default="", max_length=128)
    code_challenge_method: str = Field(default="", max_length=16)
    state: str | None = Field(default=None, max_length=mcp_oauth.MAX_STATE)
    resource: str | None = Field(default=None, max_length=mcp_oauth.MAX_URI)

    def ask(self) -> Ask:
        return Ask(**self.model_dump(include=set(AskIn.model_fields)))


class Decision(AskIn):
    allow: bool
    # An admin's proof, when they say yes. Checked and forgotten: never stored, logged or echoed.
    password: str | None = Field(default=None, max_length=256)
    code: str | None = Field(default=None, max_length=64)


# What the person has to give with a yes. Admins only: their yes gives a tool the most.
Proof = Literal["none", "password", "code", "master_key", "refused"]


class ConsentOut(BaseModel):
    client_name: str  # what the tool calls itself: shown as text, never trusted
    returns_to: str  # "this computer", "claude.ai"
    stays_here: bool  # the tool is on this person's own machine
    username: str
    registered_at: UtcDatetime
    connected_days: int
    proof: Proof


class Redirect(BaseModel):
    redirect_to: str | None  # None: nowhere to go, the page says so


async def _proof(session: AsyncSession, user: Principal) -> tuple[Proof, User | None]:
    if not user.is_admin or user.user_id == "master":  # the master key came with this request
        return "none", None
    row = await session.get(User, user.user_id)
    if row is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Sign in to continue")
    if row.types_password:
        on = await two_factor.enabled_at(session, row.id) is not None
        return ("code" if on else "password"), row
    return ("master_key" if row.auth_provider == "password" else "refused"), row


async def _prove(session: AsyncSession, user: Principal, body: Decision) -> None:
    """Refuse an admin's yes that does not come with proof of who is at the keyboard: a link
    someone sent them must not be one click away from a tool that reads as them."""
    proof, row = await _proof(session, user)
    if row is None:
        return
    if proof == "password":
        if not body.password:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "Enter your password to allow this")
        await confirm_password(session, row, body.password)
    elif proof == "code":
        if not body.code:
            raise HTTPException(
                status.HTTP_400_BAD_REQUEST, "Enter a code from your authenticator app"
            )
        await use_code(session, row, body.code, "auth.oauth.connect")
    elif proof == "master_key":
        if password_checks.blocked(row.id):
            raise HTTPException(
                status.HTTP_429_TOO_MANY_REQUESTS, "Too many attempts. Try again in a few minutes."
            )
        if not body.password:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "Enter the master key to allow this")
        if not is_master_key(body.password):
            password_checks.failed(row.id)
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "The master key is wrong")
        password_checks.reset(row.id)
    else:
        raise HTTPException(status.HTTP_403_FORBIDDEN, NO_PROOF)


@consent.get("/authorize", response_model=ConsentOut, dependencies=[Depends(enabled)])
async def look(
    request: Request, user: SignedInUser, session: SessionDep, ask: Annotated[AskIn, Query()]
) -> ConsentOut:
    """What the consent page shows, after every check of the request. Changes nothing."""
    try:
        client = await mcp_oauth.client_for(session, ask.ask(), resource(request))
    except RequestError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from None
    return ConsentOut(
        client_name=client.name,
        returns_to=mcp_oauth.shown_host(ask.redirect_uri),
        stays_here=mcp_oauth.stays_here(ask.redirect_uri),
        username=user.username,
        registered_at=client.created_at,
        connected_days=mcp_oauth.CONNECTED_FOR.days,
        proof=(await _proof(session, user))[0],
    )


@consent.post("/authorize", response_model=Redirect, dependencies=[Depends(enabled)])
async def decide(
    body: Decision, request: Request, user: SignedInUser, session: SessionDep
) -> JSONResponse:
    """A signed-in person's yes or no. Yes makes a one-time code for the tool's own address."""
    ask = body.ask()
    try:
        client = await mcp_oauth.client_for(session, ask, resource(request))
    except RequestError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from None
    to: str | None
    if not body.allow:
        to = mcp_oauth.denied(ask, issuer(request))
    else:
        await _prove(session, user, body)
        owner = await repository.user_row(session, user.user_id, user.username)
        to = await mcp_oauth.approve(session, client, owner, ask, issuer(request))
    return JSONResponse({"redirect_to": to}, headers=_NO_STORE)


class ConnectionOut(BaseModel):
    id: str
    client_name: str
    returns_to: str | None
    created_at: UtcDatetime
    last_used_at: UtcDatetime | None
    expires_at: UtcDatetime


def _connection(row: OAuthGrant) -> ConnectionOut:
    return ConnectionOut.model_validate(row, from_attributes=True)


@connections.get("", response_model=list[ConnectionOut])
async def list_connections(user: SignedInUser, session: SessionDep) -> list[ConnectionOut]:
    owner = await repository.user_row(session, user.user_id, user.username)
    return [_connection(row) for row in await mcp_oauth.connections(session, owner.id)]


@connections.delete("/{connection_id}", status_code=status.HTTP_204_NO_CONTENT)
async def remove_connection(connection_id: str, user: SignedInUser, session: SessionDep) -> None:
    owner = await repository.user_row(session, user.user_id, user.username)
    row = await session.get(OAuthGrant, connection_id)
    if row is None or row.user_id != owner.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Connection not found")
    name = row.client_name
    await session.delete(row)
    await session.commit()
    await repository.record(session, user.username, "auth.oauth.revoke", target=f"tool/{name}")


class EveryoneOut(ConnectionOut):
    username: str


class HostsIn(BaseModel):
    hosts: list[str] = Field(max_length=100)


class SchemesIn(BaseModel):
    schemes: list[str] = Field(max_length=100)


class ConnectedToolsOut(BaseModel):
    enabled: bool  # KUBEIQ_MCP_OAUTH: tools can sign in at all
    hosts: list[str]  # web addresses a tool may return to; this machine always may
    schemes: list[str]  # desktop apps a tool may return to, by the scheme of their links
    connections: list[EveryoneOut]


async def _everything(session: AsyncSession) -> ConnectedToolsOut:
    rows = await mcp_oauth.everyone(session)
    return ConnectedToolsOut(
        enabled=get_settings().mcp_oauth,
        hosts=sorted(await mcp_oauth.allowed_hosts(session)),
        schemes=sorted(await mcp_oauth.allowed_schemes(session)),
        connections=[
            EveryoneOut(**_connection(grant).model_dump(), username=username)
            for grant, username in rows
        ],
    )


@admin.get("", response_model=ConnectedToolsOut)
async def connected_tools(_: AdminUser, session: SessionDep) -> ConnectedToolsOut:
    """Every person's connected tools and the web addresses tools may return to."""
    return await _everything(session)


@admin.put("/hosts", response_model=ConnectedToolsOut)
async def put_hosts(body: HostsIn, user: AdminUser, session: SessionDep) -> ConnectedToolsOut:
    try:
        hosts = mcp_oauth.clean_hosts(body.hosts)
    except ValueError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from None
    await mcp_oauth.save_hosts(session, hosts)
    await repository.record(
        session,
        user.username,
        "settings.mcp_oauth",
        detail=f"Web tools may return to: {', '.join(hosts) or 'nowhere but this computer'}",
    )
    return await _everything(session)


@admin.put("/schemes", response_model=ConnectedToolsOut)
async def put_schemes(body: SchemesIn, user: AdminUser, session: SessionDep) -> ConnectedToolsOut:
    try:
        schemes = mcp_oauth.clean_schemes(body.schemes)
    except ValueError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from None
    await mcp_oauth.save_schemes(session, schemes)
    await repository.record(
        session,
        user.username,
        "settings.mcp_oauth",
        detail=f"Desktop tools may return to: {', '.join(schemes) or 'this computer only'}"[:500],
    )
    return await _everything(session)


@admin.delete("/{connection_id}", status_code=status.HTTP_204_NO_CONTENT)
async def remove_anyones(connection_id: str, user: AdminUser, session: SessionDep) -> None:
    row = await session.get(OAuthGrant, connection_id)
    owner = await session.get(User, row.user_id) if row else None
    if row is None or owner is None or row.org_id != DEFAULT_ORG:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Connection not found")
    name = row.client_name
    await session.delete(row)
    await session.commit()
    await repository.record(
        session,
        user.username,
        "auth.oauth.revoke",
        target=f"tool/{name}",
        detail=f"Removed by an admin. It was connected by {owner.username}",
    )
