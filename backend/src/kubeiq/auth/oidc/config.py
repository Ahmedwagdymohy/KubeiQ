"""What admins set up under Settings, Sign-In: one identity provider of each kind.

Stored as one settings document per kind. The secret inside is encrypted and write-only. OpenID
Connect is here in core (ADR 0039). SAML and LDAP are kinds the commercial package adds, built on
``Provider``; so is acting on ``rules``, which core stores and never reads.
"""

import re
import ssl
from datetime import datetime
from typing import Annotated, Any, ClassVar, Literal
from urllib.parse import urlsplit

from cryptography import x509
from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    model_validator,
)
from sqlalchemy.ext.asyncio import AsyncSession

from kubeiq.auth.models import RoleId
from kubeiq.settings import repository
from kubeiq.settings.crypto import decrypt, encrypt

Kind = Literal["oidc", "saml", "ldap"]
NAMES: dict[Kind, str] = {"oidc": "OpenID Connect", "saml": "SAML", "ldap": "LDAP"}
LOCAL = ("localhost", "127.0.0.1", "::1")


def _origin(value: str) -> str:
    value = value.rstrip("/")
    if value and not re.fullmatch(r"https?://[^/\s?#@\\]+", value):
        raise ValueError("Write the address like https://kubeiq.example.com, without a path")
    return value


def _secure_url(value: str) -> str:
    if not value:
        return value
    parts = urlsplit(value)
    if re.search(r"[\s\\]", value) or not parts.hostname or parts.username or parts.fragment:
        raise ValueError("This is not a web address")
    if parts.scheme != "https" and not (parts.scheme == "http" and parts.hostname in LOCAL):
        raise ValueError("The address must start with https://")
    return value


def certificates(pem: str) -> list[x509.Certificate]:
    try:
        return x509.load_pem_x509_certificates(pem.encode())
    except ValueError as exc:
        raise ValueError(
            "Paste the certificate as text, from BEGIN CERTIFICATE to END CERTIFICATE"
        ) from exc


def _pem(value: str) -> str:
    if value:
        certificates(value)
    return value


Text = Annotated[str, Field(max_length=512)]
Url = Annotated[str, Field(max_length=1024), AfterValidator(_secure_url)]
Pem = Annotated[str, Field(max_length=100_000), AfterValidator(_pem)]
Attribute = Annotated[str, Field(max_length=64, pattern=r"^[A-Za-z][A-Za-z0-9.;-]*$")]


class GroupRule(BaseModel):
    """People in this group get this role: everywhere, or in one project."""

    model_config = ConfigDict(str_strip_whitespace=True)

    group: str = Field(min_length=1, max_length=512)
    role: Literal["admin"] | RoleId  # or a custom role (ADR 0036)
    project_id: str | None = Field(default=None, max_length=36)

    @model_validator(mode="after")
    def _project(self) -> "GroupRule":
        if self.role == "admin":
            self.project_id = None
        elif not self.project_id:
            raise ValueError("Choose the project for each group that is not an admin group")
        return self


class Provider(BaseModel):
    """What every kind has."""

    model_config = ConfigDict(str_strip_whitespace=True)

    KIND: ClassVar[Kind]
    NEEDED: ClassVar[dict[str, str]]  # to turn it on: field and what to call it
    SECRET: ClassVar[str | None] = None
    # The saved secret goes only to where it was typed for: change one of these, type it again.
    SECRET_FOR: ClassVar[tuple[str, ...]] = ()
    # Whether only people in a listed group may sign in. OpenID Connect also works without
    # groups, by invitation (auth/oidc/accounts.py).
    NEEDS_RULES: ClassVar[bool] = True

    enabled: bool = False
    label: str = Field(default="Company SSO", min_length=1, max_length=40)
    # KubeiQ's own address as people type it. Saved, not taken from each request: what the
    # provider's answer must be meant for cannot be up to whoever sends it.
    address: Annotated[str, Field(max_length=300), AfterValidator(_origin)] = ""
    # How long the provider's answer counts before people sign in again.
    recheck_hours: int = Field(default=24, ge=1, le=720)
    rules: list[GroupRule] = Field(default_factory=list, max_length=100)

    def missing(self) -> str | None:
        """Why it cannot be turned on yet."""
        for field, name in self.NEEDED.items():
            if not getattr(self, field):
                return f"Add the {name} to turn it on"
        if self.NEEDS_RULES and not self.rules:
            return "Add at least one group. Only people in a listed group can sign in"
        return None

    def shown(self) -> dict[str, Any]:
        """More for Settings to show: the addresses to enter at the provider."""
        return {}

    def secret(self) -> str:
        """The decrypted secret of a saved configuration."""
        value = getattr(self, self.SECRET) if self.SECRET else None
        return decrypt(value) if value else ""


class Oidc(Provider):
    KIND: ClassVar[Kind] = "oidc"
    NEEDED: ClassVar[dict[str, str]] = {
        "address": "address of KubeiQ",
        "issuer": "issuer",
        "client_id": "client ID",
        "client_secret": "client secret",
    }
    SECRET: ClassVar[str | None] = "client_secret"  # noqa: S105 - a field name
    SECRET_FOR: ClassVar[tuple[str, ...]] = ("issuer", "client_id")
    NEEDS_RULES: ClassVar[bool] = False

    issuer: Url = ""
    client_id: Text = ""
    client_secret: str | None = Field(default=None, max_length=4096)
    scopes: Text = "openid email profile"
    groups_claim: Text = "groups"
    ca_certificate: Pem = ""  # when the provider's certificate comes from a private authority
    # Whose invitation a person may take at their first sign-in (ADR 0039). By default only an
    # ``email`` the provider says it verified. Both of these trust the provider further, so an
    # admin turns them on knowing what people can change about themselves there.
    # An ``email`` that comes with no ``email_verified`` at all counts.
    email_unstated: bool = False
    # The sign-in name (``preferred_username``) counts when it is an address (Entra ID).
    email_from_username: bool = False

    @property
    def redirect_uri(self) -> str:
        return f"{self.address}/api/v1/auth/sso/oidc/callback"

    def shown(self) -> dict[str, Any]:
        return {"redirect_uri": self.redirect_uri}


def _key(kind: Kind) -> str:
    return f"sso_{kind}"


class InvalidError(ValueError):
    """Why what an admin typed cannot be saved. Never repeats a value: it can be the secret."""


def parse[P: Provider](model: type[P], values: dict[str, Any]) -> P:
    try:
        return model.model_validate(values)
    except ValidationError as exc:
        first = exc.errors()[0]
        where = next((str(p) for p in first["loc"] if isinstance(p, str)), "")
        message = first["msg"].removeprefix("Value error, ")
        raise InvalidError(
            message if first["type"] == "value_error" else f"{where}: {message}"
        ) from None


async def load[P: Provider](session: AsyncSession, model: type[P]) -> P:
    """The saved configuration, or an empty one. Its secret is still encrypted."""
    return model.model_validate(await repository.get_value(session, _key(model.KIND)) or {})


async def active[P: Provider](session: AsyncSession, model: type[P]) -> P | None:
    found = await load(session, model)
    return found if found.enabled else None


def with_saved_secret[P: Provider](new: P, saved: P) -> P:
    """``new`` as it will be stored: a typed secret encrypted, a missing one taken from
    ``saved`` when it still goes to the same place."""
    if new.SECRET is None:
        return new
    typed = getattr(new, new.SECRET)
    same = all(getattr(new, f) == getattr(saved, f) for f in new.SECRET_FOR)
    value = encrypt(typed) if typed else (getattr(saved, new.SECRET) if same else None)
    return new.model_copy(update={new.SECRET: value})


async def save(session: AsyncSession, provider: Provider) -> None:
    await repository.put_value(session, _key(provider.KIND), provider.model_dump(mode="json"))


def view(provider: Provider, address: str) -> dict[str, Any]:
    """For Settings: everything but the secret. ``address`` is suggested until one is saved."""
    shown = provider.model_copy(update={"address": provider.address or address})
    out = shown.model_dump(mode="json", exclude={shown.SECRET} if shown.SECRET else None)
    if shown.SECRET:
        secret = getattr(shown, shown.SECRET)
        out["secret_set"] = bool(secret)
    out |= shown.shown()
    return out


def expires(pem: str) -> datetime | None:
    """When the last of these certificates ends."""
    return max((c.not_valid_after_utc for c in certificates(pem)), default=None)


def tls_context(ca_certificate: str) -> ssl.SSLContext:
    """Checks the server's certificate and name. With a certificate given, only it is trusted."""
    context = ssl.create_default_context(cadata=ca_certificate or None)
    if ca_certificate:  # it may be the server's own certificate instead of an authority's
        context.verify_flags |= ssl.VERIFY_X509_PARTIAL_CHAIN
    return context
