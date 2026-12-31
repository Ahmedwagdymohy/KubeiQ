"""Ways to sign in that an extension adds (``core/extensions.py``, ADR 0031).

Core has passwords, Google and one OpenID Connect provider by invitation (ADR 0039). An extension
can add kinds of provider, and can decide who a person from any provider is: by their groups, or
because they connected an account they already had. Core asks; the routes of the added kinds and
all of that logic are the extension's.
"""

from typing import TYPE_CHECKING, Protocol

from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from kubeiq.auth.passwords import verify_password
from kubeiq.db.models import User

if TYPE_CHECKING:
    from kubeiq.auth.oidc.config import Provider
    from kubeiq.auth.oidc.person import Person


class SignInOption(BaseModel):
    """One more way in, as the login page shows it."""

    id: str
    label: str  # "Acme SSO", shown as "Continue with Acme SSO"
    path: str  # below /api/v1: where to send the browser, or where to post the form
    form: bool = False  # asks for a user name and password instead of leaving the page


class SignInSource(Protocol):
    async def options(self, session: AsyncSession) -> list[SignInOption]:
        """What the login page offers besides core's own. Public, so nothing secret."""
        ...

    async def check_password(self, session: AsyncSession, user: User, password: str) -> bool:
        """Whether this is the user's password at their identity provider."""
        ...

    async def company_user(
        self, session: AsyncSession, provider: "Provider", person: "Person", link_to: str | None
    ) -> User | None:
        """The user a person from an identity provider is, or ``SignInError``. None: not this
        extension's to decide, and core's rule applies (``auth/oidc/accounts.py``)."""
        ...


_source: SignInSource | None = None


def use(source: SignInSource | None) -> None:
    global _source
    _source = source


def reads_groups() -> bool:
    """Whether anything here acts on groups at an identity provider. Without it, access that
    groups once gave cannot be kept up to date, so it does not count (ADR 0039)."""
    return _source is not None


async def options(session: AsyncSession) -> list[SignInOption]:
    return await _source.options(session) if _source else []


async def check_password(session: AsyncSession, user: User, password: str) -> bool:
    """The user's own password, wherever it is kept."""
    if user.password_hash is not None:
        return verify_password(password, user.password_hash)
    if user.types_password and _source:
        return await _source.check_password(session, user, password)
    return False


async def company_user(
    session: AsyncSession, provider: "Provider", person: "Person", link_to: str | None
) -> User | None:
    return await _source.company_user(session, provider, person, link_to) if _source else None
