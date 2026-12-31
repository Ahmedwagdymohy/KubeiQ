"""What every way of signing in ends with: a session, or first a two-factor code (ADR 0022)."""

from datetime import UTC, datetime
from urllib.parse import quote

from fastapi import Request, Response, status
from fastapi.responses import RedirectResponse
from sqlalchemy.ext.asyncio import AsyncSession

from kubeiq.auth import repository, roles, two_factor
from kubeiq.auth.deps import COOKIE, principal_for
from kubeiq.auth.models import CodeNeeded, Me, ProjectAccess, ScopeAccess
from kubeiq.core.config import Settings
from kubeiq.core.hosted import is_hosted
from kubeiq.db.models import User
from kubeiq.settings.service import changes_enabled

CODE_PATH = "/api/v1/auth/login"  # where the browser sends the second step's cookie


def app_url(base: Settings, path: str) -> str:
    """A path in the browser app: on the API's origin, or at KUBEIQ_APP_URL in development."""
    return f"{(base.app_url or '').rstrip('/')}{path}"


def safe_next(path: str | None) -> str:
    """Only a path on this site: browsers read ``//`` and a backslash as another host."""
    if not path or not path.startswith("/") or path[1:2] in ("/", "\\"):
        return "/"
    return path if path.isprintable() else "/"


async def me_view(session: AsyncSession, user_id: str, username: str, role: str) -> Me:
    known = await roles.names(session)
    projects = [
        ProjectAccess(
            project_id=p.id, project=p.name, role=m.role, role_name=roles.name_of(m.role, known)
        )
        for m, p in await repository.memberships(session, user_id)
    ]
    row = await session.get(User, user_id)
    grants = (await principal_for(session, row)).access.grants if row else ()
    access = [
        ScopeAccess(
            cluster_id=g.cluster_id,
            namespaces=sorted(g.namespaces) if g.namespaces is not None else None,
            role=g.role,
            permissions=roles.ordered(g.permissions),
        )
        for g in grants
    ]
    return Me(
        access=access,
        username=username,
        builtin=row is None or (row.password_hash is None and row.auth_provider == "password"),
        auth_provider=row.auth_provider if row else "password",
        role=role,
        projects=projects,
        changes_enabled=await changes_enabled(session),
        setup_needed=role == "admin" and not await repository.list_projects(session),
    )


def setup_view(username: str) -> Me:
    """All that someone who must set up two-factor first gets to see."""
    return Me(username=username, role="user", two_factor_setup=True)


async def start_session(
    session: AsyncSession,
    user: User,
    request: Request,
    response: Response,
    base: Settings,
    setup_only: bool = False,
) -> None:
    token = await repository.create_session(session, user, base.session_days, setup_only)
    max_age = base.session_days * 86400
    if user.access_until is not None:
        left = user.access_until - datetime.now(UTC)
        max_age = min(max_age, max(0, int(left.total_seconds())))
    response.set_cookie(
        COOKIE,
        token,
        max_age=max_age,
        httponly=True,
        samesite="lax",
        secure=request.url.scheme == "https" or is_hosted(),
        path="/",
    )


async def ask_for_code(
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
        secure=request.url.scheme == "https" or is_hosted(),
        path=CODE_PATH,
    )
    # Someone knows the password. Worth seeing when no sign-in follows.
    await repository.record(session, user.username, "auth.two_factor.asked")
    return True


async def after_password(
    session: AsyncSession,
    user: User,
    request: Request,
    response: Response,
    base: Settings,
    *,
    master: bool = False,
    detail: str | None = None,
) -> Me | CodeNeeded:
    """The password was right. 202 when a code is needed: there is no session yet, only a
    short-lived cookie that ``/auth/login/code`` takes together with the code."""
    if not master and await ask_for_code(session, user, request, response):
        response.status_code = status.HTTP_202_ACCEPTED
        return CodeNeeded()
    # The master key is the way back into a locked-out install: never a second step.
    setup_only = not master and await two_factor.must_set_up(session, user)
    await start_session(session, user, request, response, base, setup_only)
    await repository.record(session, user.username, "auth.login", detail=detail)
    if setup_only:
        return setup_view(user.username)
    return await me_view(session, user.id, user.username, user.effective_role)


async def after_redirect(
    session: AsyncSession,
    user: User,
    request: Request,
    base: Settings,
    next_path: str,
    detail: str,
) -> RedirectResponse:
    """Another site vouched for the user. It checks its own second step. An account that also
    turned KubeiQ's on is asked for the code here too, or this would be a way around it."""
    response = RedirectResponse(app_url(base, next_path), status.HTTP_303_SEE_OTHER)
    if await ask_for_code(session, user, request, response):
        response.headers["location"] = app_url(
            base, f"/login?step=code&next={quote(next_path, safe='')}"
        )
        return response
    setup_only = await two_factor.must_set_up(session, user)
    await start_session(session, user, request, response, base, setup_only)
    await repository.record(session, user.username, "auth.login", detail=detail)
    return response
