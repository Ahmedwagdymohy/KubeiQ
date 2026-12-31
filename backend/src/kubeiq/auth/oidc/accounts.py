"""Which KubeiQ user a person from the identity provider is.

Core knows one rule, for OpenID Connect: **by invitation**. An admin allows an email under Users;
the first time, the person whose provider vouches for that email gets that account, and from then
on the provider's lasting id decides and the email means nothing. Nobody is given an account that
already has another way in, so a name or an email that matches an existing user still opens
nothing (ADR 0031, point 5). An invitation to be an admin is not theirs until an admin has
confirmed who took it (ADR 0039).

Groups that decide who signs in and with which role are an extension's (``auth/providers.py``).
"""

import asyncio
from datetime import UTC, datetime, timedelta

from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from kubeiq.auth import providers, repository
from kubeiq.auth.oauth import SignInError
from kubeiq.auth.oidc.config import NAMES, Oidc, Provider, active
from kubeiq.auth.oidc.person import Person, address
from kubeiq.db.models import (
    DEFAULT_ORG,
    ExternalIdentity,
    GroupMembership,
    RefusedIdentity,
    User,
)

# One at a time in this process, so two first sign-ins cannot both take one invitation.
_lock = asyncio.Lock()
WAITS = "An admin has to confirm this first sign-in under Users"


async def user_for(
    session: AsyncSession, provider: Provider, person: Person, link_to: str | None = None
) -> User:
    """The user this person is, with the access they have as of now, or ``SignInError``.

    ``link_to``: a signed-in user who proved who they are and asked to use this provider from now
    on. Only an extension does that.
    """
    found = await providers.company_user(session, provider, person, link_to)
    if found is not None:
        return found
    if link_to is not None or not isinstance(provider, Oidc):
        raise SignInError("failed", f"Nothing here signs people in with {NAMES[provider.KIND]}")
    async with _lock:
        try:
            return await _by_invitation(session, provider, person)
        except IntegrityError:
            await session.rollback()
            raise SignInError("failed", "Another sign-in changed this account") from None


async def identity_of(session: AsyncSession, person: Person) -> ExternalIdentity | None:
    query = select(ExternalIdentity).where(
        ExternalIdentity.org_id == DEFAULT_ORG,
        ExternalIdentity.issuer == person.issuer,
        ExternalIdentity.subject == person.subject,
    )
    return (await session.execute(query)).scalar_one_or_none()


async def known(session: AsyncSession, person: Person) -> User | None:
    """The user this person signed in as before. ``SignInError`` while an admin has not confirmed
    them: until then they are nobody here, whichever rule decides."""
    identity = await identity_of(session, person)
    if identity is None:
        return None
    if identity.pending is not None:
        raise SignInError("pending", WAITS)
    return await session.get(User, identity.user_id)


async def _by_invitation(session: AsyncSession, provider: Oidc, person: Person) -> User:
    user = await known(session, person)
    first = user is None
    if user is None:
        user, way = await _invited(session, person)
        # Who becomes an admin is not left to an address alone: an admin looks at who took it.
        pending = _called(person) if user.role == "admin" else None
        session.add(
            ExternalIdentity(
                user_id=user.id,
                issuer=person.issuer,
                subject=person.subject,
                pending=pending,
                matched_by=way,
            )
        )
        if pending is not None:
            await session.commit()
            await repository.record(
                session,
                user.username,
                "auth.sso.pending",
                target=user.username,
                detail=f"{NAMES[person.kind]}, first sign-in of an admin invitation: waits for "
                "an admin to confirm it",
            )
            raise SignInError("pending", WAITS)
    if await _has_group_access(session, user):
        # Nothing read this person's groups (no extension answered): what groups once gave
        # cannot be kept up to date, so it ends. What an admin set by hand stays.
        await repository.drop_group_access(session, user)
    ends = datetime.now(UTC) + timedelta(hours=provider.recheck_hours)
    user.access_until = min(ends, person.until) if person.until else ends
    await session.commit()
    if first:
        await repository.record(
            session,
            user.username,
            "auth.sso.connect",
            target=user.username,
            detail=f"{NAMES[person.kind]}, first sign-in of an invited account",
        )
    return user


async def _has_group_access(session: AsyncSession, user: User) -> bool:
    if user.group_role is not None:
        return True
    found = await session.scalar(
        select(GroupMembership.user_id).where(GroupMembership.user_id == user.id).limit(1)
    )
    return found is not None


def _called(person: Person) -> str:
    """What the provider calls this person, for the admin who confirms them. The provider's
    words: a label to check with the person, never proof."""
    names = [n for n in dict.fromkeys(n.strip() for n in person.names) if n and n.isprintable()]
    return ", ".join(names)[:512] or "No name sent"


async def _invited(session: AsyncSession, person: Person) -> tuple[User, str]:
    """The account an admin made for this person and nobody has signed in to yet, and how the
    provider vouched for its address."""
    for email, way in zip(person.emails, person.email_ways, strict=True):
        user = await repository.get_user_by_name(session, email)
        if user is None or not await waiting(session, user):
            continue
        if await session.get(RefusedIdentity, (user.id, person.issuer, person.subject)):
            raise SignInError("not_invited", "An admin said this is not the person invited")
        return user, way
    raise SignInError(
        "not_invited",
        "Not allowed under Users"
        if person.emails
        else "The provider vouched for no email address of this person",
    )


async def waiting(session: AsyncSession, user: User) -> bool:
    """Whether this is an invitation for the OpenID Connect provider that nobody took yet: it has
    no password, belongs to no person at a provider, and its name is a plain address."""
    if user.auth_provider != "oidc" or user.password_hash is not None:
        return False
    if address(user.username) != user.username:
        return False
    taken = await session.scalar(
        select(ExternalIdentity.user_id).where(ExternalIdentity.user_id == user.id)
    )
    return taken is None


async def pending(session: AsyncSession, user_id: str) -> ExternalIdentity | None:
    """The first sign-in to this account that waits for an admin, if one does."""
    found: ExternalIdentity | None = await session.scalar(
        select(ExternalIdentity).where(
            ExternalIdentity.user_id == user_id, ExternalIdentity.pending.isnot(None)
        )
    )
    return found


async def identity(session: AsyncSession, user_id: str) -> ExternalIdentity | None:
    """Who at the provider this account belongs to, waiting or not."""
    found: ExternalIdentity | None = await session.scalar(
        select(ExternalIdentity).where(ExternalIdentity.user_id == user_id)
    )
    return found


async def refuse(session: AsyncSession, waits: ExternalIdentity) -> None:
    """It was someone else: the invitation is open again, but not for them. Not committed."""
    session.add(RefusedIdentity(user_id=waits.user_id, issuer=waits.issuer, subject=waits.subject))
    await session.delete(waits)


async def forget_refused(session: AsyncSession, user_id: str) -> None:
    """The invitation is taken for good, gone, or made anew. Not committed."""
    await session.execute(delete(RefusedIdentity).where(RefusedIdentity.user_id == user_id))


async def by_invitation(session: AsyncSession) -> Oidc | None:
    """The provider, when it is on and admins allow people by email (no groups)."""
    provider = await active(session, Oidc)
    return provider if provider is not None and not provider.rules else None


async def groups_removed(session: AsyncSession) -> int:
    """The groups of the OpenID Connect provider are gone. What they gave people becomes theirs
    as if set by hand, so admins can change it from now on; where nothing reads groups it was
    not being kept up to date and ends instead. Returns how many people. Not committed."""
    users = list(await session.scalars(select(User).where(User.auth_provider == "oidc")))
    changed = 0
    for user in users:
        if not await _has_group_access(session, user):
            continue
        if providers.reads_groups():
            await repository.groups_to_hand_set(session, user)
        else:
            await repository.drop_group_access(session, user)
        changed += 1
    return changed
