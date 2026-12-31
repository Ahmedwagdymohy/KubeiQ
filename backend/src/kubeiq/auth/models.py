"""Auth, user and project API models."""

from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, Field, field_validator

from kubeiq.auth.plan import LicenseInfo
from kubeiq.core.hosted import is_hosted
from kubeiq.core.products import ProductId, enabled

USERNAME = r"^[a-z0-9]([a-z0-9._@+-]*[a-z0-9])?$"  # an email address works too
# The names the activity log gives to what KubeiQ does by itself (automatic fixes, its own
# investigations). Nobody may be called that, or a record could be read as theirs or as its.
RESERVED_USERNAMES = frozenset({"kubeiq", "kubeiq-autofix"})


# "oidc", "saml" and "ldap" accounts belong to the company's identity provider (ADR 0031).
AuthProvider = Literal["password", "google", "oidc", "saml", "ldap"]


# Postgres cannot store a NUL, and failed names are recorded.
NO_CONTROL_CHARACTERS = r"^[^\x00-\x1f\x7f]*$"


class LoginIn(BaseModel):
    username: str = Field(min_length=1, max_length=254, pattern=NO_CONTROL_CHARACTERS)
    password: str = Field(min_length=1, max_length=256)


class CodeNeeded(BaseModel):
    """The password was right and a two-factor code is needed. Says nothing about the account."""

    two_factor_required: Literal[True] = True


class CodeIn(BaseModel):
    code: str = Field(min_length=1, max_length=64)  # from the app, or a backup code


class PasswordIn(BaseModel):
    password: str = Field(min_length=1, max_length=256)


class PasswordAndCodeIn(PasswordIn, CodeIn):
    pass


class TwoFactorOut(BaseModel):
    available: bool  # false for accounts that type no password (Google, SSO, the master key)
    enabled: bool
    enabled_at: datetime | None = None
    backup_codes_left: int = 0
    required: bool = False  # an admin requires it, so it cannot be turned off


class TwoFactorSetup(BaseModel):
    """Shown once, while setting up."""

    secret: str
    qr: list[str]  # the QR code's rows, "1" for a dark square


class BackupCodes(BaseModel):
    codes: list[str]  # shown once


class TwoFactorPolicy(BaseModel):
    required: bool


# "viewer", "editor" or the id of a custom role (ADR 0036); auth/roles.py knows which exist.
RoleId = Annotated[str, Field(min_length=1, max_length=16, pattern=r"^[a-z0-9-]+$")]


class ProjectAccess(BaseModel):
    project_id: str
    project: str
    role: str
    role_name: str


class ScopeAccess(BaseModel):
    cluster_id: str
    namespaces: list[str] | None  # None = all namespaces
    role: str
    permissions: list[str]  # what the role gives there (auth/access.py)


class Me(BaseModel):
    username: str
    role: Literal["admin", "user"]
    builtin: bool = False  # signs in with the master key, so has no password to change
    projects: list[ProjectAccess] = Field(default_factory=list)
    access: list[ScopeAccess] = Field(default_factory=list)  # empty for admins (they see all)
    changes_enabled: bool = False  # whether cluster changes are turned on for this install
    setup_needed: bool = False  # an admin, and no project yet: show the welcome setup
    auth_provider: AuthProvider = "password"
    products: list[ProductId] = Field(default_factory=enabled)  # turned on in this install
    two_factor_setup: bool = False  # must set up two-factor before anything else works
    hosted: bool = Field(default_factory=is_hosted)  # KubeiQ Cloud: we run this install


class PasswordChangeIn(BaseModel):
    current: str
    new: str = Field(min_length=8, max_length=256)


class TokenIn(BaseModel):
    name: str = Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9][A-Za-z0-9 ._-]*$")
    expires_days: int | None = Field(default=90, ge=1, le=365)  # null: never expires


class TokenOut(BaseModel):
    id: str
    name: str
    hint: str  # "kiqpat_...ab12"
    scope: Literal["read"] = "read"
    created_at: datetime
    expires_at: datetime | None
    last_used_at: datetime | None
    expired: bool


class TokenCreated(TokenOut):
    token: str  # shown once


class UserIn(BaseModel):
    username: str = Field(min_length=2, max_length=254, pattern=USERNAME)
    role: Literal["admin", "user"] = "user"
    password: str | None = Field(default=None, min_length=8, max_length=256)

    @field_validator("username")
    @classmethod
    def _not_the_platform(cls, value: str) -> str:
        if value in RESERVED_USERNAMES:
            raise ValueError("This name is kept for what KubeiQ does by itself")
        return value


EMAIL = r"^[^@\s]+@[^@\s]+\.[^@\s]+$"


class InviteIn(BaseModel):
    """Allow someone to sign in, by email, with a role (ADR 0013)."""

    email: str = Field(max_length=254, pattern=EMAIL)
    role: Literal["admin"] | RoleId = "viewer"
    project_id: str | None = None  # editors and viewers; defaults to the only project
    # How they will sign in, when the install offers more than one way without a password.
    sign_in: Literal["google", "oidc"] | None = None


class UserUpdate(BaseModel):
    role: Literal["admin", "user"] | None = None
    reset_password: bool = False
    # From now on they sign in with the company's OpenID Connect provider (ADR 0039).
    company_sign_in: bool = False


class IdentityOut(BaseModel):
    """Who at the identity provider an account belongs to. For the admin who confirms a first
    sign-in or makes the account an admin: the id is the provider's and cannot be chosen."""

    subject: str  # the provider's own lasting id for the person
    # How the invitation's address was matched: verified by the provider, or through a switch an
    # admin turned on. None: not by invitation (groups, or an account its owner connected).
    matched_by: Literal["verified", "unstated", "username"] | None = None
    since: datetime  # the first sign-in


class UserOut(BaseModel):
    id: str
    username: str
    role: Literal["admin", "user"]
    group_admin: bool = False  # admin through a group at the identity provider
    builtin: bool  # the master-key admin
    auth_provider: AuthProvider = "password"
    created_at: datetime
    projects: list[ProjectAccess] = Field(default_factory=list)
    # Invited until the first sign-in; the last successful sign-in from the activity log.
    # "waiting": someone took this admin invitation at the identity provider, and an admin has
    # to confirm it was the right person before they can sign in (ADR 0039).
    status: Literal["invited", "waiting", "active"] = "active"
    waiting_as: str | None = None  # what the provider calls whoever took it; they chose it
    identity: IdentityOut | None = None
    last_sign_in: datetime | None = None
    two_factor: bool = False


class UserCreated(UserOut):
    password: str | None = None  # shown once when generated or reset


class Usage(BaseModel):
    used: int
    max: int | None  # None = unlimited


class PlanOut(BaseModel):
    plan: str
    users: Usage
    projects: Usage
    clusters: Usage
    pricing_url: str  # where plans are compared and bought; empty once there is a license
    features: list[str] = Field(default_factory=list)  # paid features that are on
    license: LicenseInfo | None = None
    accepts_keys: bool = False  # whether a license key can be added in Settings


class UsersOut(BaseModel):
    users: list[UserOut]
    max_users: int | None  # None = unlimited
    plan: str
    # How an allowed email can sign in without a password: "google", "oidc". Empty: they get one.
    invite_with: list[Literal["google", "oidc"]] = Field(default_factory=list)


class Scope(BaseModel):
    cluster_id: str = Field(min_length=1)
    namespaces: list[str] = Field(default_factory=list)  # empty = all namespaces


class Member(BaseModel):
    user_id: str
    role: RoleId = "viewer"


class ProjectIn(BaseModel):
    name: str = Field(min_length=2, max_length=64)
    description: str | None = Field(default=None, max_length=500)
    scopes: list[Scope] = Field(default_factory=list)
    members: list[Member] = Field(default_factory=list)


class MemberOut(Member):
    username: str


class ProjectOut(BaseModel):
    id: str
    name: str
    description: str | None
    scopes: list[Scope]
    members: list[MemberOut]
    # Through their groups at the identity provider; changed there, not here (ADR 0031).
    group_members: list[MemberOut] = Field(default_factory=list)
    created_at: datetime


class AuditOut(BaseModel):
    id: int
    created_at: datetime
    username: str
    action: str
    target: str | None
    cluster_id: str | None
    namespace: str | None
    detail: str | None
    ok: bool
