"""Database access for users, sessions, projects and audit events."""

import hashlib
import secrets
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import ColumnElement, delete, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from kubeiq.auth.access import BUILT_IN, usable
from kubeiq.db.models import (
    DEFAULT_ORG,
    AuditEvent,
    AuthSession,
    CustomRole,
    ExternalIdentity,
    GroupMembership,
    Project,
    ProjectMember,
    SignInChallenge,
    User,
)


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


async def get_user_by_name(session: AsyncSession, username: str) -> User | None:
    query = select(User).where(User.org_id == DEFAULT_ORG, User.username == username)
    return (await session.execute(query)).scalar_one_or_none()


async def ensure_admin(session: AsyncSession, username: str) -> User:
    """The built-in admin row (password is the master key, so no hash is stored)."""
    user = await get_user_by_name(session, username)
    if user is None:
        user = User(username=username, role="admin", password_hash=None)
        session.add(user)
        await session.commit()
    return user


async def user_row(session: AsyncSession, user_id: str, username: str) -> User:
    """The caller's own row, to hang things on. Calls with the master key act as the built-in
    admin, who has one too."""
    return await session.get(User, user_id) or await ensure_admin(session, username)


async def list_users(session: AsyncSession) -> list[User]:
    query = select(User).where(User.org_id == DEFAULT_ORG).order_by(User.created_at)
    return list((await session.execute(query)).scalars())


async def count_users(session: AsyncSession) -> int:
    query = select(func.count()).select_from(User).where(User.org_id == DEFAULT_ORG)
    return int((await session.execute(query)).scalar_one())


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def access_ended(user: User) -> bool:
    """Whether the user's identity provider has to vouch for them again (ADR 0031)."""
    return user.access_until is not None and _aware(user.access_until) <= datetime.now(UTC)


async def create_session(
    session: AsyncSession, user: User, days: int, setup_only: bool = False
) -> str:
    token = secrets.token_urlsafe(32)
    ends = datetime.now(UTC) + timedelta(days=days)
    session.add(
        AuthSession(
            token_hash=token_hash(token),
            user_id=user.id,
            expires_at=min(ends, _aware(user.access_until)) if user.access_until else ends,
            setup_only=setup_only,
        )
    )
    await session.commit()
    return token


async def session_for_token(session: AsyncSession, token: str) -> tuple[AuthSession, User] | None:
    """The session and its user, limited ones included: check ``setup_only``."""
    row = await session.get(AuthSession, token_hash(token))
    if row is None:
        return None
    if _aware(row.expires_at) < datetime.now(UTC):
        await session.delete(row)
        await session.commit()
        return None
    user = await session.get(User, row.user_id)
    return (row, user) if user and not access_ended(user) else None


async def user_for_token(session: AsyncSession, token: str) -> User | None:
    """The user of a full session. None while they still have to set up two-factor."""
    found = await session_for_token(session, token)
    return found[1] if found and not found[0].setup_only else None


async def delete_session(session: AsyncSession, token: str) -> None:
    await session.execute(delete(AuthSession).where(AuthSession.token_hash == token_hash(token)))
    await session.commit()


async def delete_challenges(session: AsyncSession, user_id: str) -> None:
    """Sign-ins that passed the first step and wait for a code must start again."""
    await session.execute(delete(SignInChallenge).where(SignInChallenge.user_id == user_id))
    await session.commit()


async def delete_user_sessions(session: AsyncSession, user_id: str) -> None:
    await delete_challenges(session, user_id)
    await session.execute(delete(AuthSession).where(AuthSession.user_id == user_id))
    await session.commit()


async def custom_roles(session: AsyncSession) -> list[CustomRole]:
    query = select(CustomRole).where(CustomRole.org_id == DEFAULT_ORG).order_by(CustomRole.name)
    return list((await session.scalars(query)).all())


async def permissions_of(session: AsyncSession, roles: set[str]) -> dict[str, frozenset[str]]:
    """What each of these roles gives. Nothing for one that does not exist."""
    found = {role: BUILT_IN.get(role, frozenset()) for role in roles}
    if custom := roles - BUILT_IN.keys():
        for row in await custom_roles(session):
            if row.id in custom:
                found[row.id] = usable(row.permissions)
    return found


Membership = ProjectMember | GroupMembership


async def memberships(session: AsyncSession, user_id: str) -> list[tuple[Membership, Project]]:
    """The user's projects and their role in each, set by hand or given by their groups. A role
    that adds nothing to another one in the same project is left out, so there is one entry per
    project unless custom roles give different things."""
    by_hand = select(ProjectMember, Project).join(Project, Project.id == ProjectMember.project_id)
    by_group = select(GroupMembership, Project).join(
        Project, Project.id == GroupMembership.project_id
    )
    found: list[tuple[Membership, Project]] = []
    for row in (await session.execute(by_hand.where(ProjectMember.user_id == user_id))).all():
        found.append((row[0], row[1]))
    for given in (await session.execute(by_group.where(GroupMembership.user_id == user_id))).all():
        found.append((given[0], given[1]))
    gives = await permissions_of(session, {member.role for member, _ in found})

    def covered(at: int) -> bool:
        member, project = found[at]
        mine = gives[member.role]
        return any(
            p.id == project.id and (mine < gives[m.role] or (mine == gives[m.role] and other < at))
            for other, (m, p) in enumerate(found)
        )

    return [entry for at, entry in enumerate(found) if not covered(at)]


async def list_projects(session: AsyncSession) -> list[Project]:
    query = select(Project).where(Project.org_id == DEFAULT_ORG).order_by(Project.name)
    return list((await session.execute(query)).scalars())


async def project_members(
    session: AsyncSession, project_id: str
) -> list[tuple[ProjectMember, User]]:
    query = (
        select(ProjectMember, User)
        .join(User, User.id == ProjectMember.user_id)
        .where(ProjectMember.project_id == project_id)
        .order_by(User.username)
    )
    return [(m, u) for m, u in (await session.execute(query)).all()]


async def group_members(
    session: AsyncSession, project_id: str
) -> list[tuple[GroupMembership, User]]:
    """Who has the project through their groups at the identity provider."""
    query = (
        select(GroupMembership, User)
        .join(User, User.id == GroupMembership.user_id)
        .where(GroupMembership.project_id == project_id)
        .order_by(User.username)
    )
    return [(m, u) for m, u in (await session.execute(query)).all()]


async def make_local(session: AsyncSession, user: User) -> None:
    """Turn an identity provider's account into one of KubeiQ's own. It keeps the access it has
    now, from then on as if an admin had set it by hand. By hand there is one role per project: of
    several custom ones, the one that was set by hand stays, or else the first."""
    await groups_to_hand_set(session, user)
    await session.execute(delete(ExternalIdentity).where(ExternalIdentity.user_id == user.id))
    user.access_until = None
    user.auth_provider = "password"
    await session.commit()


async def groups_to_hand_set(session: AsyncSession, user: User) -> None:
    """What the user's groups gave them becomes theirs as if an admin had set it by hand, so an
    admin can change it. Not committed."""
    held: dict[str, str] = {}
    for member, project in await memberships(session, user.id):
        if project.id not in held or isinstance(member, ProjectMember):
            held[project.id] = member.role
    for model in (ProjectMember, GroupMembership):
        await session.execute(delete(model).where(model.user_id == user.id))
    session.add_all(ProjectMember(project_id=p, user_id=user.id, role=r) for p, r in held.items())
    user.role = user.effective_role
    user.group_role = None


async def drop_group_access(session: AsyncSession, user: User) -> None:
    """End what the user's groups gave them. What an admin set by hand stays. Not committed."""
    await session.execute(delete(GroupMembership).where(GroupMembership.user_id == user.id))
    user.group_role = None


async def set_members(
    session: AsyncSession, project_id: str, members: list[tuple[str, str]]
) -> None:
    await session.execute(delete(ProjectMember).where(ProjectMember.project_id == project_id))
    for user_id, role in members:
        session.add(ProjectMember(project_id=project_id, user_id=user_id, role=role))
    await session.commit()


async def record(
    session: AsyncSession,
    username: str,
    action: str,
    *,
    target: str | None = None,
    cluster_id: str | None = None,
    namespace: str | None = None,
    detail: str | None = None,
    ok: bool = True,
) -> None:
    session.add(
        AuditEvent(
            username=username,
            action=action,
            target=target,
            cluster_id=cluster_id,
            namespace=namespace,
            detail=detail,
            ok=ok,
        )
    )
    await session.commit()


async def list_audit(session: AsyncSession, limit: int = 100) -> list[AuditEvent]:
    query = (
        select(AuditEvent)
        .where(AuditEvent.org_id == DEFAULT_ORG)
        .order_by(AuditEvent.created_at.desc(), AuditEvent.id.desc())
        .limit(limit)
    )
    return list((await session.execute(query)).scalars())


def audit_filters(
    username: str | None = None,
    action: str | None = None,
    target_kind: str | None = None,
    cluster_id: str | None = None,
    q: str | None = None,
) -> list[ColumnElement[bool]]:
    """The filters of the activity log: who, what (an action or its prefix like "k8s."), which
    kind of target, which cluster, and free text."""
    conditions = [AuditEvent.org_id == DEFAULT_ORG]
    if username:
        conditions.append(AuditEvent.username == username)
    if action:
        conditions.append(
            AuditEvent.action.startswith(action)
            if action.endswith(".")
            else AuditEvent.action == action
        )
    if target_kind:
        conditions.append(AuditEvent.target.startswith(f"{target_kind}/"))
    if cluster_id:
        conditions.append(AuditEvent.cluster_id == cluster_id)
    if q:
        like = f"%{q.lower()}%"
        conditions.append(
            or_(
                func.lower(AuditEvent.target).like(like),
                func.lower(AuditEvent.detail).like(like),
                func.lower(AuditEvent.username).like(like),
                func.lower(AuditEvent.action).like(like),
            )
        )
    return conditions


def scopes_of(project: Project) -> list[dict[str, Any]]:
    return list(project.scopes or [])


def clusters_of(projects: list[Project]) -> set[str]:
    """Distinct clusters across projects: the clusters KubeiQ works with (ADR 0012)."""
    return {scope["cluster_id"] for p in projects for scope in scopes_of(p)}


async def project_clusters(session: AsyncSession) -> set[str]:
    return clusters_of(await list_projects(session))
