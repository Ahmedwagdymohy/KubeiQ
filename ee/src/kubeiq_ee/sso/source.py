"""What the core asks about these ways to sign in (``kubeiq/auth/providers.py``)."""

import asyncio

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from kubeiq.auth.oauth import SignInError
from kubeiq.auth.providers import SignInOption
from kubeiq.db.models import ExternalIdentity, User
from kubeiq_ee.sso import config, directory

PATHS = {
    "oidc": "/auth/sso/oidc/start",
    "saml": "/auth/sso/saml/start",
    "ldap": "/auth/sso/ldap/login",
}


class Source:
    async def options(self, session: AsyncSession) -> list[SignInOption]:
        """Also after a license ended, so that nobody is locked out (ADR 0031)."""
        found = []
        for kind, model in config.MODELS.items():
            if provider := await config.active(session, model):
                found.append(
                    SignInOption(
                        id=kind, label=provider.label, path=PATHS[kind], form=kind == "ldap"
                    )
                )
        return found

    async def check_password(self, session: AsyncSession, user: User, password: str) -> bool:
        """A directory user confirming their password: the same person, not just the same name."""
        provider = await config.active(session, config.Ldap)
        identity = await session.scalar(
            select(ExternalIdentity).where(ExternalIdentity.user_id == user.id)
        )
        if provider is None or identity is None or identity.issuer != directory.issuer(provider):
            return False
        try:
            return await asyncio.to_thread(
                directory.is_password, provider, identity.subject, password
            )
        except (SignInError, directory.WrongPasswordError):
            return False
