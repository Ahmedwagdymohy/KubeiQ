"""FastAPI dependencies: who is calling, and may they do this?"""

import time
from collections import defaultdict, deque
from collections.abc import Callable
from dataclasses import dataclass, replace
from typing import Annotated, Any, Literal

from fastapi import Depends, HTTPException, Request, status
from sqlalchemy.ext.asyncio import AsyncSession

from kubeiq.auth import mcp_oauth, repository, tokens
from kubeiq.auth.access import Access, Grant, Permission
from kubeiq.auth.master import is_master_key
from kubeiq.core.config import get_settings
from kubeiq.db.models import DEFAULT_ORG, User
from kubeiq.db.session import get_session

COOKIE = "kubeiq_session"


@dataclass(frozen=True)
class Principal:
    user_id: str
    username: str
    role: Literal["admin", "user"]
    access: Access
    token: tokens.TokenRef | None = None  # set when the call uses a personal API token
    setup_only: bool = False  # must set up two-factor before anything else (ADR 0022)

    @property
    def is_admin(self) -> bool:
        return self.role == "admin"


def org_of(user: Principal | None = None) -> str:
    """The organisation whose data a caller reads and writes; without a caller, the one
    KubeiQ's own work (Watch, a scan) is for. One install is one organisation today. The hosted
    version answers here, from the principal, and nowhere else."""
    return DEFAULT_ORG


async def admin_access(session: AsyncSession) -> Access:
    return Access(admin=True, in_projects=frozenset(await repository.project_clusters(session)))


async def principal_for(session: AsyncSession, user: User) -> Principal:
    if user.effective_role == "admin":
        return Principal(user.id, user.username, "admin", await admin_access(session))
    held = await repository.memberships(session, user.id)
    gives = await repository.permissions_of(session, {member.role for member, _ in held})
    grants = []
    for member, project in held:
        for scope in repository.scopes_of(project):
            names = scope.get("namespaces") or []
            grants.append(
                Grant(
                    cluster_id=scope["cluster_id"],
                    namespaces=frozenset(names) if names else None,
                    role=member.role,
                    custom=gives[member.role],
                )
            )
    return Principal(user.id, user.username, "user", Access(grants=tuple(grants)))


_READS = "__kubeiq_token_may_call__"


def reads[F: Callable[..., Any]](endpoint: F) -> F:
    """Mark a POST route as one that only reads the cluster, so personal API tokens may call it.

    Tokens may use GET routes and nothing else; a new route is closed to them until someone
    decides otherwise here. Goes under the router's decorator.
    """
    setattr(endpoint, _READS, True)
    return endpoint


_MCP = "__kubeiq_mcp_endpoint__"


def mcp_endpoint[F: Callable[..., Any]](endpoint: F) -> F:
    """Mark the one route a connected AI tool's OAuth token opens (ADR 0054)."""
    setattr(endpoint, _MCP, True)
    return endpoint


_SETUP = "__kubeiq_before_two_factor__"


def before_two_factor[F: Callable[..., Any]](endpoint: F) -> F:
    """Mark a route that works for someone who must set up two-factor first. Every other route is
    closed to them. Goes under the router's decorator."""
    setattr(endpoint, _SETUP, True)
    return endpoint


async def _token_principal(request: Request, session: AsyncSession, value: str) -> Principal:
    """The token's user as they are now, limited to reading (ADR 0018)."""
    endpoint = request.scope.get("endpoint")
    if mcp_oauth.is_access_token(value):
        # Off means off: a token given while it was on opens nothing either.
        on = get_settings().mcp_oauth
        connected = await mcp_oauth.authenticate(session, value) if on else None
        if connected is None:
            raise HTTPException(
                status.HTTP_401_UNAUTHORIZED,
                "This connection does not work. It may have expired or been removed",
                headers={"WWW-Authenticate": 'Bearer error="invalid_token"'},
            )
        if not getattr(endpoint, _MCP, False):
            raise HTTPException(
                status.HTTP_403_FORBIDDEN,
                "API tokens of a connected AI tool only open KubeiQ's MCP endpoint",
            )
        grant, user = connected
        ref = tokens.TokenRef(grant.id, grant.client_name, "connected tool")
    else:
        found = await tokens.authenticate(session, value)
        if found is None:
            raise HTTPException(
                status.HTTP_401_UNAUTHORIZED,
                "This API token does not work. It may have expired or been revoked",
                headers={"WWW-Authenticate": "Bearer"},
            )
        ref, user = found
    may_call = request.method in ("GET", "HEAD") or getattr(endpoint, _READS, False)
    if not may_call:
        # Changes to clusters, settings and users are audited, refused attempts included.
        await tokens.record_use(
            session,
            ref,
            user.username,
            "auth.token.refused",
            target=f"{request.method} {request.url.path}"[:512],
            detail="API tokens are read-only",
            ok=False,
        )
        raise HTTPException(
            status.HTTP_403_FORBIDDEN, "API tokens are read-only. Do this in the KubeiQ app"
        )
    principal = await principal_for(session, user)
    return replace(principal, token=ref, access=replace(principal.access, read_only=True))


async def current_principal(
    request: Request, session: Annotated[AsyncSession, Depends(get_session)]
) -> Principal:
    auth = request.headers.get("authorization", "")
    if auth.lower().startswith("bearer "):
        value = auth[7:].strip()
        if tokens.is_token(value) or mcp_oauth.is_access_token(value):
            return await _token_principal(request, session, value)
        if is_master_key(value):
            # API calls with the master key act as the built-in admin without touching the DB.
            return Principal(
                "master", get_settings().admin_username, "admin", await admin_access(session)
            )
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid API key")
    token = request.cookies.get(COOKIE)
    found = await repository.session_for_token(session, token) if token else None
    if found is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Sign in to continue")
    row, user = found
    if not row.setup_only:
        return await principal_for(session, user)
    if not getattr(request.scope.get("endpoint"), _SETUP, False):
        raise HTTPException(
            status.HTTP_403_FORBIDDEN, "Set up two-factor sign-in to continue using KubeiQ"
        )
    # Knows who they are and nothing else: no projects, no admin rights.
    return Principal(user.id, user.username, "user", Access(), setup_only=True)


CurrentUser = Annotated[Principal, Depends(current_principal)]


async def signed_in(user: CurrentUser) -> Principal:
    """Someone in person: a session or the master key, not a personal API token."""
    if user.token:
        raise HTTPException(
            status.HTTP_403_FORBIDDEN, "API tokens cannot do this. Sign in to KubeiQ instead"
        )
    return user


SignedInUser = Annotated[Principal, Depends(signed_in)]


async def require_admin(user: SignedInUser) -> Principal:
    if not user.is_admin:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Only admins can do this")
    return user


AdminUser = Annotated[Principal, Depends(require_admin)]


# "Your projects do not allow you to ... namespace shop here"
_WORDS: dict[Permission, str] = {
    "read": "view",
    "logs": "read logs in",
    "investigate": "investigate",
    "notes": "write notes for",
    "fix": "apply fixes in",
    "edit": "change",
    "scale": "scale workloads in",
    "restart": "restart workloads in",
    "jobs": "run jobs in",
    "delete": "delete objects in",
    "cordon": "cordon nodes across",
    "drain": "drain nodes across",
    "files": "read container files in",
    "exec": "open a terminal in",
}


def check(user: Principal, permission: Permission, cluster_id: str, namespace: str | None) -> None:
    """Raise 403 unless the user's roles give this permission in this cluster and namespace."""
    if not user.access.can(permission, cluster_id, namespace):
        where = f"namespace {namespace}" if namespace else "all namespaces"
        verb = _WORDS.get(permission, "change")
        raise HTTPException(
            status.HTTP_403_FORBIDDEN, f"Your projects do not allow you to {verb} {where} here"
        )


class LoginThrottle:
    """At most 5 failed sign-ins per username per 5 minutes. Also counts calls: ``allow``."""

    def __init__(self, limit: int = 5, window: float = 300) -> None:
        self.limit, self.window = limit, window
        self._failures: dict[str, deque[float]] = defaultdict(deque)

    def blocked(self, username: str) -> bool:
        attempts = self._failures.get(username)
        if attempts is None:
            return False
        while attempts and time.monotonic() - attempts[0] > self.window:
            attempts.popleft()
        if not attempts:  # anyone can make up a name or an address: keep none that is idle
            del self._failures[username]
        return len(attempts) >= self.limit

    def failed(self, username: str) -> None:
        self._failures[username].append(time.monotonic())

    def allow(self, key: str) -> bool:
        """Count one call. False when the key has used up its calls for now."""
        if self.blocked(key):
            return False
        self.failed(key)
        return True

    def reset(self, username: str) -> None:
        self._failures.pop(username, None)


throttle = LoginThrottle()
password_checks = LoginThrottle()  # a signed-in user confirming their password, by user id
