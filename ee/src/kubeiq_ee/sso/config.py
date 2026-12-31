"""The paid kinds of company sign-in: SAML and LDAP. OpenID Connect and what every kind shares
are in core (``kubeiq/auth/oidc/config.py``, ADR 0039); this module adds to them and hands them on,
so the rest of this package has one place to import from.
"""

from typing import Annotated, Any, ClassVar, Literal

from pydantic import Field

from kubeiq.auth.oidc.config import (
    LOCAL,
    NAMES,
    Attribute,
    GroupRule,
    Kind,
    Oidc,
    Pem,
    Provider,
    Text,
    Url,
    active,
    certificates,
    expires,
    load,
    save,
    tls_context,
    view,
    with_saved_secret,
)

__all__ = [
    "FEATURE",
    "LOCAL",
    "MODELS",
    "NAMES",
    "GroupRule",
    "Kind",
    "Ldap",
    "Oidc",
    "Provider",
    "Saml",
    "active",
    "certificates",
    "expires",
    "load",
    "save",
    "tls_context",
    "view",
    "with_saved_secret",
]

# The license feature (kubeiq/auth/plans.py): SAML, LDAP, and groups that decide roles.
FEATURE = "sso"


class Saml(Provider):
    KIND: ClassVar[Kind] = "saml"
    NEEDED: ClassVar[dict[str, str]] = {
        "address": "address of KubeiQ",
        "entity_id": "identity provider's entity ID",
        "sso_url": "sign-on URL",
        "certificate": "signing certificate",
    }

    entity_id: Text = ""  # the identity provider's
    sso_url: Url = ""
    certificate: Pem = ""  # one or more: providers publish the next one before they switch
    subject_attribute: Text = ""  # empty: the NameID
    name_attribute: Text = "email"
    groups_attribute: Text = "groups"

    @property
    def audience(self) -> str:
        """KubeiQ's own entity ID."""
        return f"{self.address}/api/v1/auth/sso/saml"

    @property
    def acs_url(self) -> str:
        return f"{self.address}/api/v1/auth/sso/saml/acs"

    def shown(self) -> dict[str, Any]:
        return {"audience": self.audience, "acs_url": self.acs_url}


class Ldap(Provider):
    KIND: ClassVar[Kind] = "ldap"
    NEEDED: ClassVar[dict[str, str]] = {
        "host": "server",
        "bind_dn": "service account",
        "bind_password": "service account's password",
        "base_dn": "search base",
    }
    SECRET: ClassVar[str | None] = "bind_password"  # noqa: S105 - a field name
    SECRET_FOR: ClassVar[tuple[str, ...]] = ("host", "port", "bind_dn")

    label: str = Field(default="Company Directory", min_length=1, max_length=40)
    directory: Literal["ad", "ldap"] = "ad"  # Active Directory, or any other
    host: Annotated[str, Field(max_length=253, pattern=r"^([A-Za-z0-9.-]+|[0-9A-Fa-f:]+)?$")] = ""
    port: int = Field(default=636, ge=1, le=65535)
    security: Literal["ldaps", "starttls"] = "ldaps"  # there is no unencrypted option
    ca_certificate: Pem = ""
    bind_dn: Text = ""
    bind_password: str | None = Field(default=None, max_length=1024)
    base_dn: Text = ""
    login_attribute: Attribute = "sAMAccountName"

    @property
    def url(self) -> str:
        host = f"[{self.host}]" if ":" in self.host else self.host
        return f"ldaps://{host}:{self.port}"


MODELS: dict[Kind, type[Provider]] = {"oidc": Oidc, "saml": Saml, "ldap": Ldap}
