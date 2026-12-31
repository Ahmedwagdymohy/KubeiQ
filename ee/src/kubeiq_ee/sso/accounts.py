"""From a person the provider vouched for to a KubeiQ user with the access their groups give.

Who they are is decided by the provider's lasting id and nothing else. A name or an email that
matches an existing account never opens it.
"""

import asyncio
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from kubeiq.auth import plan, repository, roles, two_factor
from kubeiq.auth.access import BUILT_IN
from kubeiq.auth.models import RESERVED_USERNAMES
from kubeiq.auth.oauth import SignInError
from kubeiq.core.config import get_settings
from kubeiq.db.models import DEFAULT_ORG, ExternalIdentity, GroupMembership, User
from kubeiq_ee.sso.config import FEATURE, NAMES, GroupRule, Provider
from kubeiq_ee.sso.person import Person

# One at a time in this process, so two first sign-ins cannot both take the plan's last place.
_lock = asyncio.Lock()


@dataclass(frozen=True)
class GroupAccess:
    """What someone's groups give them. What an admin set by hand is not in here."""

    admin: bool = False
    projects: dict[str, frozenset[str]] = field(default_factory=dict)  # the roles in each

    def at_most(self, held: "GroupAccess", gives: dict[str, frozenset[str]]) -> "GroupAccess":
        """Never more than ``held``: a role may go down or away, not up. ``gives``: the
        permissions of every role in either."""
        projects: dict[str, frozenset[str]] = {}
        for project_id, wanted in self.projects.items():
            had = held.projects.get(project_id, frozenset())
            down = {r for r in wanted if any(gives[r] <= gives[h] for h in had)}
            kept = {h for h in had if any(gives[h] <= gives[r] for r in wanted)}
            if down | kept:
                projects[project_id] = _largest(down | kept, gives)
        return GroupAccess(self.admin and held.admin, projects)

    def roles(self) -> set[str]:
        return {role for given in self.projects.values() for role in given}


def _largest(roles: set[str], gives: dict[str, frozenset[str]]) -> frozenset[str]:
    """Without the roles that add nothing to another one."""
    return frozenset(r for r in roles if not any(gives[r] < gives[o] for o in roles))


def from_groups(rules: list[GroupRule], groups: frozenset[str]) -> GroupAccess | None:
    """None when none of the listed groups is theirs: they may not sign in."""
    matching = [r for r in rules if r.group in groups]
    if not matching:
        return None
    projects: dict[str, set[str]] = {}
    for rule in matching:
        if rule.role != "admin" and rule.project_id:
            projects.setdefault(rule.project_id, set()).add(rule.role)
    return GroupAccess(
        any(r.role == "admin" for r in matching),
        # An editor may do everything, so no other role adds to it.
        {p: frozenset({"editor"} if "editor" in r else r) for p, r in projects.items()},
    )


async def describe(session: AsyncSession, access: GroupAccess) -> str:
    """ "Admin", or "editor of Shop, viewer of Platform"."""
    if access.admin:
        return "Admin"
    names = {p.id: p.name for p in await repository.list_projects(session)}
    known = await roles.names(session)
    parts = [
        f"{role if role in BUILT_IN else roles.name_of(role, known)} of {names[p]}"
        for p, given in access.projects.items()
        if p in names
        for role in given
    ]
    return ", ".join(sorted(parts)) or "no project"


async def sign_in(
    session: AsyncSession, provider: Provider, person: Person, link_to: str | None = None
) -> User:
    """The user this person is, with the access they have as of now.

    ``link_to``: a signed-in user who proved who they are and asked to use this provider from now
    on. Without it an unknown person gets a new account.
    """
    async with _lock:
        try:
            return await _sign_in(session, provider, person, link_to)
        except IntegrityError:
            await session.rollback()
            raise SignInError("failed", "Another sign-in changed this account") from None


async def _sign_in(
    session: AsyncSession, provider: Provider, person: Person, link_to: str | None
) -> User:
    user = await _known(session, person)
    access = from_groups(provider.rules, person.groups)
    licensed = plan.has_feature(FEATURE)
    if access is None:
        if user is not None:
            await _end_access(session, user)
        elif not person.groups:
            raise SignInError("no_access", "The provider sent no groups for this person")
        raise SignInError("no_access", "In none of the groups that may use KubeiQ")
    if link_to is not None and (user is None or user.id != link_to):
        if user is not None:
            raise SignInError("already_connected", "This company account opens another user")
        user = await _connect(session, person, link_to)
    elif user is None:
        user = await _create(session, person, licensed)
    held = await _held(session, user)
    if not licensed:  # the license ended: everyone keeps what they have, nobody gets more
        gives = await repository.permissions_of(session, access.roles() | held.roles())
        access = access.at_most(held, gives)
    existing = {p.id for p in await repository.list_projects(session)}
    projects = {p: r for p, r in access.projects.items() if p in existing}
    access = GroupAccess(access.admin, projects)
    ends = datetime.now(UTC) + timedelta(hours=provider.recheck_hours)
    user.access_until = min(ends, person.until) if person.until else ends
    user.group_role = "admin" if access.admin else None
    await session.execute(delete(GroupMembership).where(GroupMembership.user_id == user.id))
    session.add_all(
        GroupMembership(project_id=p, user_id=user.id, role=role)
        for p, given in projects.items()
        for role in given
    )
    await session.commit()
    if access != held:
        await repository.record(
            session,
            user.username,
            "auth.sso.access",
            target=user.username,
            detail=f"{NAMES[person.kind]} groups: {await describe(session, access)}",
        )
    return user


async def _known(session: AsyncSession, person: Person) -> User | None:
    query = (
        select(User)
        .join(ExternalIdentity, ExternalIdentity.user_id == User.id)
        .where(
            ExternalIdentity.org_id == DEFAULT_ORG,
            ExternalIdentity.issuer == person.issuer,
            ExternalIdentity.subject == person.subject,
        )
    )
    return (await session.execute(query)).scalar_one_or_none()


async def _held(session: AsyncSession, user: User) -> GroupAccess:
    query = select(GroupMembership.project_id, GroupMembership.role).where(
        GroupMembership.user_id == user.id
    )
    projects: dict[str, set[str]] = {}
    for project_id, role in (await session.execute(query)).all():
        projects.setdefault(project_id, set()).add(role)
    return GroupAccess(
        user.group_role == "admin", {p: frozenset(given) for p, given in projects.items()}
    )


async def _end_access(session: AsyncSession, user: User) -> None:
    """In none of the groups any more: open sessions and API tokens stop now. What an admin set
    by hand stays on record and counts again if they come back."""
    user.group_role = None
    user.access_until = datetime.now(UTC)
    await session.execute(delete(GroupMembership).where(GroupMembership.user_id == user.id))
    await session.commit()
    await repository.delete_user_sessions(session, user.id)
    await repository.record(
        session, user.username, "auth.sso.ended", target=user.username, detail="No group left"
    )


def username_for(person: Person) -> str:
    """A name people recognise. Only a label: it opens nothing."""
    for name in person.names:
        clean = re.sub(r"[^a-z0-9._@+-]+", "-", name.strip().lower())[:254].strip("._@+-")
        if len(clean) >= 2 and clean not in RESERVED_USERNAMES:
            return clean
    return f"user-{repository.token_hash(person.issuer + person.subject)[:12]}"


async def _create(session: AsyncSession, person: Person, licensed: bool) -> User:
    if not licensed:
        raise SignInError("license", "The license no longer covers new SSO users")
    base = get_settings()
    await repository.ensure_admin(session, base.admin_username)
    username = username_for(person)
    if await repository.get_user_by_name(session, username):
        # Perhaps the same person, perhaps someone who got a leaver's address. Not ours to guess.
        raise SignInError("name_taken", f"{username} exists and is not connected to this person")
    if plan.reached(await repository.count_users(session), plan.max_users()):
        raise SignInError("plan_full", f"The {plan.plan_name()} plan has no room for more users")
    user = User(username=username, role="user", password_hash=None, auth_provider=person.kind)
    session.add(user)
    await session.flush()
    session.add(ExternalIdentity(user_id=user.id, issuer=person.issuer, subject=person.subject))
    await session.commit()
    await repository.record(
        session, username, "user.create", target=username, detail=f"by {NAMES[person.kind]} sign-in"
    )
    return user


async def _connect(session: AsyncSession, person: Person, user_id: str) -> User:
    """The user's own account now belongs to the provider. Its password goes: someone who leaves
    the company must not keep a second way in."""
    user = await session.get(User, user_id)
    if user is None or not can_connect(user):
        raise SignInError("failed", "This account cannot be connected")
    if not plan.has_feature(FEATURE):
        raise SignInError("license", "The license does not cover connecting accounts")
    await session.execute(delete(ExternalIdentity).where(ExternalIdentity.user_id == user.id))
    session.add(ExternalIdentity(user_id=user.id, issuer=person.issuer, subject=person.subject))
    user.password_hash = None
    user.auth_provider = person.kind
    await session.commit()
    if not user.types_password:  # the provider has its own second step, and this one asked for a
        await two_factor.remove(session, user.id)  # password that is gone
    await repository.delete_user_sessions(session, user.id)  # opened the old way
    await repository.record(
        session, user.username, "auth.sso.connect", target=user.username, detail=NAMES[person.kind]
    )
    return user


def can_connect(user: User) -> bool:
    """Everyone but the master key admin, who is the way back in."""
    return user.username != get_settings().admin_username
