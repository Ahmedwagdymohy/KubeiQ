"""User management (admins only). The plan limits how many users can be added."""

import re
from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from kubeiq.auth import google, plan, plans, providers, repository, roles, tokens, two_factor
from kubeiq.auth.access import BUILT_IN
from kubeiq.auth.deps import AdminUser
from kubeiq.auth.models import (
    EMAIL,
    AuditOut,
    IdentityOut,
    InviteIn,
    PlanOut,
    ProjectAccess,
    Usage,
    UserCreated,
    UserIn,
    UserOut,
    UsersOut,
    UserUpdate,
)
from kubeiq.auth.oidc import accounts as oidc_accounts
from kubeiq.auth.oidc.person import address
from kubeiq.auth.passwords import generate_password, hash_password
from kubeiq.core.config import Settings, get_settings
from kubeiq.db.models import (
    AuditEvent,
    ExternalIdentity,
    GroupMembership,
    ProjectMember,
    RefusedIdentity,
    User,
)
from kubeiq.db.session import get_session
from kubeiq.sharing import service as sharing

router = APIRouter(tags=["users"])

SessionDep = Annotated[AsyncSession, Depends(get_session)]
SettingsDep = Annotated[Settings, Depends(get_settings)]


def _builtin(user: User, base: Settings) -> bool:
    return user.username == base.admin_username and user.password_hash is None


@router.get("/roles", response_model=roles.RolesOut)
async def list_roles(admin: AdminUser, session: SessionDep) -> roles.RolesOut:
    """The roles a project member can have, and what roles are made of."""
    return roles.RolesOut(
        roles=await roles.all_roles(session),
        permissions=roles.CATALOGUE,
        can_manage=plan.has_feature(roles.FEATURE),
    )


async def _sign_ins(session: AsyncSession) -> dict[str, datetime]:
    """The newest successful sign-in per username."""
    rows = await session.execute(
        select(AuditEvent.username, func.max(AuditEvent.created_at))
        .where(AuditEvent.action == "auth.login", AuditEvent.ok.is_(True))
        .group_by(AuditEvent.username)
    )
    return {name: at for name, at in rows.all()}


async def _out(
    session: AsyncSession, user: User, base: Settings, sign_ins: dict[str, datetime] | None = None
) -> UserOut:
    bound = await oidc_accounts.identity(session, user.id)
    waits = bound if bound is not None and bound.pending is not None else None
    known = await roles.names(session)
    projects = [
        ProjectAccess(
            project_id=p.id, project=p.name, role=m.role, role_name=roles.name_of(m.role, known)
        )
        for m, p in await repository.memberships(session, user.id)
    ]
    return UserOut(
        id=user.id,
        username=user.username,
        role=user.effective_role,
        group_admin=user.group_role == "admin",
        builtin=_builtin(user, base),
        auth_provider=user.auth_provider,
        created_at=user.created_at,
        projects=projects,
        status="waiting"
        if waits is not None
        else "active"
        if _builtin(user, base) or user.username in (sign_ins or {})
        else "invited",
        waiting_as=waits.pending if waits is not None else None,
        identity=_identity(bound) if bound is not None else None,
        last_sign_in=(sign_ins or {}).get(user.username),
        two_factor=await two_factor.enabled_at(session, user.id) is not None,
    )


MATCHED = {
    "verified": "address verified by the provider",
    "unstated": "address not called verified by the provider, let in by a setting",
    "username": "address taken from the sign-in name, let in by a setting",
}


def _identity(bound: ExternalIdentity) -> IdentityOut:
    known = bound.matched_by if bound.matched_by in MATCHED else None
    return IdentityOut(subject=bound.subject, matched_by=known, since=bound.created_at)


def _who(bound: ExternalIdentity) -> str:
    """For the activity log: which person at the provider this is about."""
    how = MATCHED.get(bound.matched_by or "", "not by invitation")
    return (
        f"provider id {bound.subject}, first sign-in {bound.created_at:%Y-%m-%d %H:%M} UTC, {how}"
    )


async def _get(session: AsyncSession, user_id: str) -> User:
    user = await session.get(User, user_id)
    if user is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "User not found")
    return user


@router.get("/plan", response_model=PlanOut)
async def plan_usage(admin: AdminUser, session: SessionDep) -> PlanOut:
    """What the plan allows and what this install uses."""
    projects = await repository.list_projects(session)
    now = plan.current()
    return PlanOut(
        plan=now.plan,
        users=Usage(used=await repository.count_users(session), max=plan.max_users()),
        projects=Usage(used=len(projects), max=plan.max_projects()),
        clusters=Usage(used=len(repository.clusters_of(projects)), max=plan.max_clusters()),
        pricing_url=plan.PRICING_URL if now.license is None else "",
        features=sorted(now.features),
        license=now.license,
        accepts_keys=plan.accepts_keys(),
    )


@router.get("/plans", response_model=plans.Matrix)
async def plan_matrix() -> plans.Matrix:
    """What each plan includes. The same list the checks and the docs use (``auth/plans.py``)."""
    return plans.matrix()


@router.get("/users", response_model=UsersOut)
async def list_users(admin: AdminUser, session: SessionDep, base: SettingsDep) -> UsersOut:
    await repository.ensure_admin(session, base.admin_username)
    sign_ins = await _sign_ins(session)
    users = [await _out(session, u, base, sign_ins) for u in await repository.list_users(session)]
    return UsersOut(
        users=users,
        max_users=plan.max_users(),
        plan=plan.plan_name(),
        invite_with=await _invite_with(session),
    )


async def _invite_with(session: AsyncSession) -> list[Literal["google", "oidc"]]:
    """The ways an allowed email signs in without a password, the default first."""
    ways: list[Literal["google", "oidc"]] = []
    if await google.load_config(session) is not None:
        ways.append("google")
    if await oidc_accounts.by_invitation(session) is not None:
        ways.append("oidc")
    return ways


async def _check_room(session: AsyncSession) -> None:
    if plan.reached(await repository.count_users(session), plan.max_users()):
        raise HTTPException(
            status.HTTP_402_PAYMENT_REQUIRED,
            f"The {plan.plan_name()} plan allows up to {plan.max_users()} users. "
            f"{plan.upgrade_hint()}",
        )


@router.post("/users/invite", response_model=UserCreated, status_code=status.HTTP_201_CREATED)
async def invite_user(
    body: InviteIn, admin: AdminUser, session: SessionDep, base: SettingsDep
) -> UserCreated:
    """Allow an email to sign in. With Google sign-in or the company's OpenID Connect provider
    on they use that; otherwise they get a password, shown once. Editors and viewers join the
    project at once."""
    await repository.ensure_admin(session, base.admin_username)
    await _check_room(session)
    # Lower case for plain letters only: in other alphabets it can turn one address into
    # another (the Kelvin sign becomes "k").
    email = "".join(c.lower() if c.isascii() else c for c in body.email.strip())
    ways = await _invite_with(session)
    if body.sign_in and body.sign_in not in ways:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT, "That way to sign in is not turned on"
        )
    way = body.sign_in or (ways[0] if ways else None)
    if way == "oidc" and address(email) != email:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, PLAIN_ADDRESS)
    if await repository.get_user_by_name(session, email):
        raise HTTPException(status.HTTP_409_CONFLICT, f"{email} is already allowed")
    project = None
    if body.role != "admin":
        await roles.check_given(session, body.role)
        projects = await repository.list_projects(session)
        if body.project_id:
            project = next((p for p in projects if p.id == body.project_id), None)
        elif len(projects) == 1:
            project = projects[0]
        if project is None:
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_CONTENT,
                "Choose the project they will work in" if projects else "Create a project first",
            )
    password = None if way else generate_password()
    user = User(
        username=email,
        role="admin" if body.role == "admin" else "user",
        password_hash=hash_password(password) if password else None,
        auth_provider=way or "password",
    )
    session.add(user)
    await session.commit()
    if project is not None:
        members = [
            (m.user_id, m.role) for m, _ in await repository.project_members(session, project.id)
        ]
        await repository.set_members(session, project.id, [*members, (user.id, body.role)])
    known = await roles.names(session)
    await repository.record(
        session,
        admin.username,
        "user.invite",
        target=email,
        detail=body.role if body.role in {"admin", *BUILT_IN} else known.get(body.role),
    )
    out = await _out(session, user, base)
    return UserCreated(**out.model_dump(), password=password)


@router.post("/users", response_model=UserCreated, status_code=status.HTTP_201_CREATED)
async def create_user(
    body: UserIn, admin: AdminUser, session: SessionDep, base: SettingsDep
) -> UserCreated:
    await repository.ensure_admin(session, base.admin_username)
    await _check_room(session)
    if await repository.get_user_by_name(session, body.username):
        raise HTTPException(status.HTTP_409_CONFLICT, f"User {body.username} already exists")
    password = body.password or generate_password()
    user = User(username=body.username, role=body.role, password_hash=hash_password(password))
    session.add(user)
    await session.commit()
    await repository.record(session, admin.username, "user.create", target=body.username)
    out = await _out(session, user, base)
    return UserCreated(**out.model_dump(), password=None if body.password else password)


PLAIN_ADDRESS = (
    "For the company sign-in an email can have only plain letters, digits and . _ % + ' - in "
    "it. Allow them with such an address"
)


async def _to_company_sign_in(session: AsyncSession, user: User, body: UserUpdate) -> None:
    """Turn an account with a password (or Google) into an invitation for the OpenID Connect
    provider: it keeps its roles, and belongs to whoever the provider names with this email at
    their first sign-in. An admin does this, who could as well remove and allow them again."""
    if body.reset_password:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "Choose one of the two")
    if await oidc_accounts.by_invitation(session) is None:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            "Turn on OpenID Connect under Sign-In first. With groups there, people connect their "
            "own account under Account",
        )
    if user.external:
        raise HTTPException(
            status.HTTP_409_CONFLICT, f"{user.username} signs in with the company account already"
        )
    if not re.fullmatch(EMAIL, user.username):
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            f"The provider finds people by email, and {user.username} is not one. Allow their "
            "email under Users instead",
        )
    if address(user.username) != user.username:  # the one form invitations are matched in
        raise HTTPException(status.HTTP_409_CONFLICT, PLAIN_ADDRESS)
    user.password_hash = None
    user.auth_provider = "oidc"
    await oidc_accounts.forget_refused(session, user.id)  # a new invitation
    await two_factor.remove(session, user.id)  # it asked for a password that is gone


def _what_changed(user: User, body: UserUpdate, was_external: bool) -> str:
    if body.company_sign_in:
        return "company sign-in instead of a password"
    if not body.reset_password:
        return f"role {user.role}"
    return "password instead of the company sign-in" if was_external else "password reset"


@router.patch("/users/{user_id}", response_model=UserCreated)
async def update_user(
    user_id: str, body: UserUpdate, admin: AdminUser, session: SessionDep, base: SettingsDep
) -> UserCreated:
    user = await _get(session, user_id)
    if _builtin(user, base):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "The built-in admin cannot be changed")
    if body.role == "user" and user.group_role == "admin" and not providers.reads_groups():
        user.group_role = None  # nothing here reads groups, so nothing would give it back
    if body.role == "user" and user.group_role == "admin":
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            f"{user.username} is an admin through a company group. Take them out of the group, "
            "or change the group's role under Sign-In",
        )
    password, was_external = None, user.external
    if body.company_sign_in:
        await _to_company_sign_in(session, user, body)
    if body.role:
        user.role = body.role
    if body.reset_password:
        password = generate_password()
        user.password_hash = hash_password(password)
        if was_external:  # the way back in when the identity provider or the license is gone
            await oidc_accounts.forget_refused(session, user.id)
            await repository.make_local(session, user)
    await session.commit()
    if body.reset_password or body.company_sign_in:
        # Often a lost or leaked account, or one that changes hands: nothing of theirs keeps working
        await repository.delete_user_sessions(session, user.id)
        await tokens.delete_user_tokens(session, user.id)
        await sharing.forget_user(session, user.id)
    detail = _what_changed(user, body, was_external)
    bound = await oidc_accounts.identity(session, user.id)
    if body.role == "admin" and bound is not None:
        # Whoever holds this identity is an admin from now on: say which one it was.
        detail = f"{detail}; {_who(bound)}"
    await repository.record(
        session, admin.username, "user.update", target=user.username, detail=detail
    )
    out = await _out(session, user, base)
    return UserCreated(**out.model_dump(), password=password)


async def _waiting(session: AsyncSession, user_id: str) -> tuple[User, ExternalIdentity]:
    user = await _get(session, user_id)
    identity = await oidc_accounts.pending(session, user.id)
    if identity is None:
        raise HTTPException(status.HTTP_409_CONFLICT, "No first sign-in waits for this user")
    return user, identity


@router.post("/users/{user_id}/first-sign-in", status_code=status.HTTP_204_NO_CONTENT)
async def confirm_first_sign_in(user_id: str, admin: AdminUser, session: SessionDep) -> None:
    """An admin says: the person who took this admin invitation is the one it was for. Only then
    can they sign in (ADR 0039)."""
    user, identity = await _waiting(session, user_id)
    identity.pending = None
    await oidc_accounts.forget_refused(session, user.id)
    await session.commit()
    await repository.record(
        session,
        admin.username,
        "user.first_sign_in.confirm",
        target=user.username,
        detail=_who(identity),
    )


@router.delete("/users/{user_id}/first-sign-in", status_code=status.HTTP_204_NO_CONTENT)
async def refuse_first_sign_in(user_id: str, admin: AdminUser, session: SessionDep) -> None:
    """It was someone else. The invitation is open again for the person it was meant for, and
    whoever took it does not get it a second time."""
    user, identity = await _waiting(session, user_id)
    who = _who(identity)
    await oidc_accounts.refuse(session, identity)
    await session.commit()
    await repository.record(
        session, admin.username, "user.first_sign_in.refuse", target=user.username, detail=who
    )


@router.delete("/users/{user_id}/two-factor", status_code=status.HTTP_204_NO_CONTENT)
async def reset_two_factor(user_id: str, admin: AdminUser, session: SessionDep) -> None:
    """For someone who lost their device and backup codes. Their password stays as it is."""
    user = await _get(session, user_id)
    if user.id == admin.user_id:  # or a borrowed admin session could skip the password and code
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Turn off your own under Account")
    if await two_factor.enabled_at(session, user.id) is None:
        raise HTTPException(status.HTTP_409_CONFLICT, "Two-factor sign-in is not on for this user")
    await two_factor.remove(session, user.id)
    await repository.delete_user_sessions(session, user.id)
    await repository.record(session, admin.username, "user.two_factor.reset", target=user.username)


@router.delete("/users/{user_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_user(
    user_id: str, admin: AdminUser, session: SessionDep, base: SettingsDep
) -> None:
    user = await _get(session, user_id)
    if _builtin(user, base):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "The built-in admin cannot be removed")
    if user.id == admin.user_id:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "You cannot remove yourself")
    username = user.username
    await repository.delete_user_sessions(session, user.id)
    await tokens.delete_user_tokens(session, user.id)
    await sharing.forget_user(session, user.id)
    await two_factor.remove(session, user.id)
    for model in (ProjectMember, GroupMembership, ExternalIdentity, RefusedIdentity):
        await session.execute(delete(model).where(model.user_id == user.id))
    await session.delete(user)
    await session.commit()
    await repository.record(session, admin.username, "user.delete", target=username)


class AuditPage(BaseModel):
    items: list[AuditOut]
    total: int


@router.get("/audit/search", response_model=AuditPage)
async def search_audit(
    admin: AdminUser,
    session: SessionDep,
    username: str | None = None,
    action: str | None = None,
    target_kind: str | None = None,
    cluster_id: str | None = None,
    q: Annotated[str | None, Query(max_length=200)] = None,
    offset: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[int, Query(ge=1, le=200)] = 25,
) -> AuditPage:
    """The activity log with filters (``repository.audit_filters``) and pages."""
    conditions = repository.audit_filters(username, action, target_kind, cluster_id, q)
    total = await session.scalar(select(func.count()).select_from(AuditEvent).where(*conditions))
    rows = await session.execute(
        select(AuditEvent)
        .where(*conditions)
        .order_by(AuditEvent.created_at.desc(), AuditEvent.id.desc())
        .offset(offset)
        .limit(limit)
    )
    return AuditPage(
        items=[AuditOut.model_validate(e, from_attributes=True) for e in rows.scalars()],
        total=int(total or 0),
    )


@router.get("/audit", response_model=list[AuditOut])
async def audit(
    admin: AdminUser,
    session: SessionDep,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
) -> list[AuditOut]:
    return [
        AuditOut.model_validate(e, from_attributes=True)
        for e in await repository.list_audit(session, limit)
    ]
