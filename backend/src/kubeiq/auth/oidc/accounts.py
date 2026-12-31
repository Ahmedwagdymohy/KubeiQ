"""Which KubeiQ user a person from the identity provider is.

Core knows one rule, for OpenID Connect: **by invitation**. An admin allows an email under Users;
the first time, the person whose provider names that email gets that account, and from then on the
provider's lasting id decides and the email means nothing. Nobody is given an account that already
has another way in, so a name or an email that matches an existing user still opens nothing
(ADR 0031, point 5).

Groups that decide who signs in and with which role are an extension's (``auth/providers.py``).
"""

import asyncio
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from kubeiq.auth import providers, repository
from kubeiq.auth.oauth import SignInError
from kubeiq.auth.oidc.config import NAMES, Oidc, Provider, active
from kubeiq.auth.oidc.person import Person
from kubeiq.db.models import DEFAULT_ORG, ExternalIdentity, User

# One at a time in this process, so two first sign-ins cannot both take one invitation.
_lock = asyncio.Lock()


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


async def known(session: AsyncSession, person: Person) -> User | None:
    """The user this person signed in as before."""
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


async def _by_invitation(session: AsyncSession, provider: Oidc, person: Person) -> User:
    user = await known(session, person)
    first = user is None
    if user is None:
        user = await _invited(session, person)
        session.add(ExternalIdentity(user_id=user.id, issuer=person.issuer, subject=person.subject))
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


async def _invited(session: AsyncSession, person: Person) -> User:
    """The account an admin made for this person and nobody has signed in to yet."""
    for email in person.emails:
        user = await repository.get_user_by_name(session, email)
        if user is not None and await waiting(session, user):
            return user
    raise SignInError(
        "not_invited",
        "Not allowed under Users"
        if person.emails
        else "The provider sent no email address for this person",
    )


async def waiting(session: AsyncSession, user: User) -> bool:
    """Whether this is an invitation for the OpenID Connect provider that nobody took yet: it has
    no password and belongs to no person at a provider."""
    if user.auth_provider != "oidc" or user.password_hash is not None:
        return False
    taken = await session.scalar(
        select(ExternalIdentity.user_id).where(ExternalIdentity.user_id == user.id)
    )
    return taken is None


async def by_invitation(session: AsyncSession) -> Oidc | None:
    """The provider, when it is on and admins allow people by email (no groups)."""
    provider = await active(session, Oidc)
    return provider if provider is not None and not provider.rules else None
