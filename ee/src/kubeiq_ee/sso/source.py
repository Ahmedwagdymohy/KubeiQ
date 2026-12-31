"""What the core asks about these ways to sign in (``kubeiq/auth/providers.py``)."""

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from kubeiq.auth.oauth import SignInError
from kubeiq.auth.oidc import outbound
from kubeiq.auth.oidc.person import Person
from kubeiq.auth.providers import SignInOption
from kubeiq.db.models import ExternalIdentity, User
from kubeiq_ee.sso import accounts, config, directory
from kubeiq_ee.sso.config import Ldap, Provider, Saml

# OpenID Connect is core's and core lists it (ADR 0039).
PATHS: dict[type[Provider], str] = {
    Saml: "/auth/sso/saml/start",
    Ldap: "/auth/sso/ldap/login",
}


class Source:
    async def options(self, session: AsyncSession) -> list[SignInOption]:
        """Also after a license ended, so that nobody is locked out (ADR 0031)."""
        found = []
        for model, path in PATHS.items():
            if provider := await config.active(session, model):
                found.append(
                    SignInOption(id=model.KIND, label=provider.label, path=path, form=model is Ldap)
                )
        return found

    async def check_password(self, session: AsyncSession, user: User, password: str) -> bool:
        """A directory user confirming their password: the same person, not just the same name."""
        provider = await config.active(session, Ldap)
        identity = await session.scalar(
            select(ExternalIdentity).where(ExternalIdentity.user_id == user.id)
        )
        if provider is None or identity is None or identity.issuer != directory.issuer(provider):
            return False
        try:
            return await outbound.in_thread(
                directory.is_password, provider, identity.subject, password
            )
        except (SignInError, directory.WrongPasswordError):
            return False

    async def company_user(
        self, session: AsyncSession, provider: Provider, person: Person, link_to: str | None
    ) -> User | None:
        """Groups decide, or an account is being connected. An OpenID Connect provider with no
        groups is core's: people are allowed by email there (ADR 0039)."""
        if isinstance(provider, config.Oidc) and not provider.rules:
            if link_to is not None:  # or the groups, of which there are none, would end access
                raise SignInError("failed", "Accounts are connected only where groups decide")
            return None
        return await accounts.sign_in(session, provider, person, link_to)
