"""Persistence models. Every table carries ``org_id`` for future multi-tenancy (ADR 0002)."""

import uuid
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any, ClassVar, Literal

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    DateTime,
    Dialect,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    TypeDecorator,
    UniqueConstraint,
    false,
    text,
    true,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

DEFAULT_ORG = "default"


def _now() -> datetime:
    return datetime.now(UTC)


class UtcDateTime(TypeDecorator[datetime]):
    """Times are stored and read as UTC. SQLite keeps no time zone and hands back bare values,
    which browsers would take for their own local time."""

    impl = DateTime(timezone=True)
    cache_ok = True

    def process_bind_param(self, value: datetime | None, dialect: Dialect) -> datetime | None:
        return value.astimezone(UTC) if value is not None and value.tzinfo else value

    def process_result_value(self, value: datetime | None, dialect: Dialect) -> datetime | None:
        return value.replace(tzinfo=UTC) if value is not None and value.tzinfo is None else value


class Base(DeclarativeBase):
    type_annotation_map: ClassVar[dict[Any, Any]] = {
        datetime: UtcDateTime(),
        dict[str, Any]: JSON,
    }


class InvestigationStatus(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"

    @property
    def finished(self) -> bool:
        return self in {InvestigationStatus.COMPLETED, InvestigationStatus.FAILED}


class Investigation(Base):
    __tablename__ = "investigations"
    __table_args__ = (Index("ix_investigations_org_created", "org_id", "created_at"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    org_id: Mapped[str] = mapped_column(String(64), default=DEFAULT_ORG, index=True)
    cluster_id: Mapped[str] = mapped_column(String(255), index=True)
    namespace: Mapped[str | None] = mapped_column(String(255))
    status: Mapped[str] = mapped_column(String(16), default=InvestigationStatus.QUEUED)
    created_at: Mapped[datetime] = mapped_column(default=_now)
    started_at: Mapped[datetime | None]
    finished_at: Mapped[datetime | None]
    llm_model: Mapped[str | None] = mapped_column(String(255))
    healthy: Mapped[bool | None]
    incident_count: Mapped[int] = mapped_column(Integer, default=0)
    summary: Mapped[str | None] = mapped_column(Text)  # top root cause, for history lists
    severity: Mapped[str | None] = mapped_column(String(16))
    report: Mapped[dict[str, Any] | None]
    error: Mapped[str | None] = mapped_column(Text)
    tokens: Mapped[int | None] = mapped_column(Integer)  # model tokens this run used
    # Who started it when it was not a person: "alert:<alert source id>" (ADR 0024).
    origin: Mapped[str | None] = mapped_column(String(64))
    # Who asked for it. None: KubeiQ itself (Watch, an alert, an automatic fix).
    started_by: Mapped[str | None] = mapped_column(String(254))
    # What they cost in US dollars; None when the price of any of them is not known.
    cost: Mapped[float | None] = mapped_column(Float)

    @property
    def from_alert(self) -> bool:
        return (self.origin or "").startswith("alert:")

    events: Mapped[list["InvestigationEvent"]] = relationship(
        back_populates="investigation",
        cascade="all, delete-orphan",
        order_by="InvestigationEvent.seq",
    )


class InvestigationEvent(Base):
    __tablename__ = "investigation_events"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    investigation_id: Mapped[str] = mapped_column(
        ForeignKey("investigations.id", ondelete="CASCADE"), index=True
    )
    org_id: Mapped[str] = mapped_column(String(64), default=DEFAULT_ORG, server_default=DEFAULT_ORG)
    seq: Mapped[int] = mapped_column(Integer)
    step: Mapped[str] = mapped_column(String(32))
    status: Mapped[str] = mapped_column(String(16))
    detail: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(default=_now)

    investigation: Mapped[Investigation] = relationship(back_populates="events")


class IncidentMessage(Base):
    """One message in the follow-up chat on an incident of an investigation."""

    __tablename__ = "incident_messages"
    __table_args__ = (Index("ix_incident_messages_thread", "investigation_id", "incident_id"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    org_id: Mapped[str] = mapped_column(String(64), default=DEFAULT_ORG)
    investigation_id: Mapped[str] = mapped_column(
        ForeignKey("investigations.id", ondelete="CASCADE")
    )
    incident_id: Mapped[str] = mapped_column(String(512))
    role: Mapped[str] = mapped_column(String(16))  # "user" or "assistant"
    author: Mapped[str | None] = mapped_column(String(254))  # who asked; None for answers
    content: Mapped[str] = mapped_column(Text)
    model: Mapped[str | None] = mapped_column(String(255))  # which model answered
    fell_back: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    created_at: Mapped[datetime] = mapped_column(default=_now)


class Fix(Base):
    """A fix from a diagnosis (ADR 0023): reviewed, then applied, checked and maybe undone.

    ``data`` holds the exact edits, encrypted because a typed value may be a credential. It is
    dropped when it is no longer needed. Everything else here is safe to show and to log.
    """

    __tablename__ = "fixes"
    __table_args__ = (Index("ix_fixes_incident", "investigation_id", "incident_id"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    org_id: Mapped[str] = mapped_column(String(64), default=DEFAULT_ORG)
    investigation_id: Mapped[str] = mapped_column(
        ForeignKey("investigations.id", ondelete="CASCADE")
    )
    incident_id: Mapped[str] = mapped_column(String(512))
    cluster_id: Mapped[str] = mapped_column(String(255))
    namespace: Mapped[str] = mapped_column(String(253))
    target: Mapped[str] = mapped_column(String(512))  # "deployments/web", as in the activity log
    summary: Mapped[str] = mapped_column(Text)
    user_id: Mapped[str] = mapped_column(String(36))  # only they may apply their own review
    username: Mapped[str] = mapped_column(String(254))
    # review | applying | applied | failed | unknown | undoing | undone
    status: Mapped[str] = mapped_column(String(16), default="review")
    data: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(default=_now)
    applied_at: Mapped[datetime | None] = mapped_column()
    detail: Mapped[str | None] = mapped_column(Text)  # why it failed, or what to know about it
    # checking | fixed | failing | other | unknown
    verdict: Mapped[str | None] = mapped_column(String(16))
    verdict_detail: Mapped[str | None] = mapped_column(Text)
    checked_at: Mapped[datetime | None] = mapped_column()
    undone_at: Mapped[datetime | None] = mapped_column()
    undone_by: Mapped[str | None] = mapped_column(String(254))
    # The proposal of an AI tool this review was made from (ADR 0054), if any.
    proposal_id: Mapped[str | None] = mapped_column(String(36), index=True)


class ConnectCode(Base):
    """A one-time code that lets connect.sh hand a cluster's access to KubeiQ (ADR 0014).

    Only a hash of the code is stored. It expires, works once, and records how it went so the
    page that created it can show the result live.
    """

    __tablename__ = "connect_codes"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    org_id: Mapped[str] = mapped_column(String(64), default=DEFAULT_ORG)
    code_hash: Mapped[str] = mapped_column(String(64), unique=True)
    created_by: Mapped[str] = mapped_column(String(254))
    project_id: Mapped[str | None] = mapped_column(String(36))  # where the cluster goes
    replaces: Mapped[str | None] = mapped_column(String(512))  # a cluster it takes the place of
    created_at: Mapped[datetime] = mapped_column(default=_now)
    expires_at: Mapped[datetime]
    used_at: Mapped[datetime | None]
    state: Mapped[str] = mapped_column(String(16), default="waiting")  # waiting, connected, failed
    cluster_id: Mapped[str | None] = mapped_column(String(512))
    detail: Mapped[str | None] = mapped_column(Text)  # the last error, or the cluster's version
    note: Mapped[str | None] = mapped_column(Text)  # e.g. why it was not added to the project


class AgentCluster(Base):
    """A cluster connected through the KubeiQ Agent (ADR 0017).

    Only hashes are stored: of the one-time install code (until the agent registers with it)
    and of the agent token it receives. Revoking clears the token hash, so it stops working.
    """

    __tablename__ = "agent_clusters"
    __table_args__ = (UniqueConstraint("org_id", "name", name="uq_agent_clusters_org_name"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    org_id: Mapped[str] = mapped_column(String(64), default=DEFAULT_ORG, index=True)
    name: Mapped[str] = mapped_column(String(64))
    project_id: Mapped[str | None] = mapped_column(String(36))
    created_by: Mapped[str] = mapped_column(String(254))
    created_at: Mapped[datetime] = mapped_column(default=_now)
    code_hash: Mapped[str | None] = mapped_column(String(64), unique=True)
    code_expires_at: Mapped[datetime | None]
    token_hash: Mapped[str | None] = mapped_column(String(64), unique=True)
    registered_at: Mapped[datetime | None]
    revoked_at: Mapped[datetime | None]
    last_seen_at: Mapped[datetime | None]
    agent_version: Mapped[str | None] = mapped_column(String(64))
    kubernetes_version: Mapped[str | None] = mapped_column(String(64))


class AppSetting(Base):
    """A settings document per org, e.g. key "ai". Secret fields inside are encrypted."""

    __tablename__ = "app_settings"

    org_id: Mapped[str] = mapped_column(String(64), primary_key=True, default=DEFAULT_ORG)
    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[dict[str, Any]]
    updated_at: Mapped[datetime] = mapped_column(default=_now, onupdate=_now)


class UserPreference(Base):
    """A preference of one person, e.g. key "pinned". The master key admin uses id "master"."""

    __tablename__ = "user_preferences"

    org_id: Mapped[str] = mapped_column(String(64), primary_key=True, default=DEFAULT_ORG)
    user_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[Any] = mapped_column(JSON)
    updated_at: Mapped[datetime] = mapped_column(default=_now, onupdate=_now)


class ClusterSetting(Base):
    """What admins set per cluster: a display name, labels, default namespace, usage thresholds.

    A row is created the first time KubeiQ lists the cluster, which records when it was added.
    """

    __tablename__ = "cluster_settings"

    org_id: Mapped[str] = mapped_column(String(64), primary_key=True, default=DEFAULT_ORG)
    cluster_id: Mapped[str] = mapped_column(String(512), primary_key=True)
    display_name: Mapped[str | None] = mapped_column(String(64))
    labels: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)  # [{name, color}]
    namespace: Mapped[str | None] = mapped_column(String(253))
    metrics: Mapped[bool] = mapped_column(Boolean, default=True)
    cpu_warning: Mapped[int] = mapped_column(Integer, default=60)
    cpu_critical: Mapped[int] = mapped_column(Integer, default=80)
    memory_warning: Mapped[int] = mapped_column(Integer, default=60)
    memory_critical: Mapped[int] = mapped_column(Integer, default=80)
    # Notification routing for this cluster (channels and events), see 08.
    alerts: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(default=_now)


class UsageSample(Base):
    """Measured usage of a cluster (ADR 0015). ``seconds`` is the span one sample stands for:
    60 for raw samples, 600 once older samples are averaged."""

    __tablename__ = "usage_samples"
    __table_args__ = (Index("ix_usage_cluster_at", "cluster_id", "at"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    org_id: Mapped[str] = mapped_column(String(64), default=DEFAULT_ORG)
    cluster_id: Mapped[str] = mapped_column(String(512))
    at: Mapped[datetime] = mapped_column(default=_now)
    seconds: Mapped[int] = mapped_column(Integer, default=60)
    cpu_used: Mapped[float | None] = mapped_column(Float)
    cpu_capacity: Mapped[float | None] = mapped_column(Float)
    memory_used: Mapped[float | None] = mapped_column(Float)
    memory_capacity: Mapped[float | None] = mapped_column(Float)
    pods_running: Mapped[int | None] = mapped_column(Integer)
    pods: Mapped[int | None] = mapped_column(Integer)
    nodes_ready: Mapped[int | None] = mapped_column(Integer)
    nodes: Mapped[int | None] = mapped_column(Integer)


class AssistantConversation(Base):
    """A conversation with the cluster assistant: one user's, about one cluster."""

    __tablename__ = "assistant_conversations"
    __table_args__ = (Index("ix_assistant_user", "user_id", "updated_at"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    org_id: Mapped[str] = mapped_column(String(64), default=DEFAULT_ORG)
    user_id: Mapped[str] = mapped_column(String(36))
    cluster_id: Mapped[str] = mapped_column(String(512))
    title: Mapped[str] = mapped_column(String(120))
    created_at: Mapped[datetime] = mapped_column(default=_now)
    updated_at: Mapped[datetime] = mapped_column(default=_now)


class AssistantMessage(Base):
    __tablename__ = "assistant_messages"
    __table_args__ = (Index("ix_assistant_messages", "conversation_id"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    conversation_id: Mapped[str] = mapped_column(
        ForeignKey("assistant_conversations.id", ondelete="CASCADE")
    )
    org_id: Mapped[str] = mapped_column(String(64), default=DEFAULT_ORG, server_default=DEFAULT_ORG)
    role: Mapped[str] = mapped_column(String(16))  # "user" or "assistant"
    content: Mapped[str] = mapped_column(Text)
    steps: Mapped[list[str]] = mapped_column(JSON, default=list)  # what the answer looked at
    model: Mapped[str | None] = mapped_column(String(255))  # which model answered
    fell_back: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    created_at: Mapped[datetime] = mapped_column(default=_now)


class StoredKubeconfig(Base):
    """A kubeconfig file added in Settings. ``content`` is encrypted."""

    __tablename__ = "kubeconfigs"
    __table_args__ = (UniqueConstraint("org_id", "name", name="uq_kubeconfigs_org_name"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    org_id: Mapped[str] = mapped_column(String(64), default=DEFAULT_ORG, index=True)
    name: Mapped[str] = mapped_column(String(64))
    content: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(default=_now)


class User(Base):
    """A person who can sign in. The built-in admin signs in with the master key instead."""

    __tablename__ = "users"
    __table_args__ = (UniqueConstraint("org_id", "username", name="uq_users_org_username"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    org_id: Mapped[str] = mapped_column(String(64), default=DEFAULT_ORG, index=True)
    username: Mapped[str] = mapped_column(String(254))  # may be an email address
    password_hash: Mapped[str | None] = mapped_column(String(255))
    role: Mapped[str] = mapped_column(String(16), default="user")  # "admin" or "user"
    # "password", "google" for accounts created by Google sign-in (ADR 0013), or the kind of
    # identity provider the account belongs to: "oidc", "saml", "ldap" (ADR 0031)
    auth_provider: Mapped[str] = mapped_column(
        String(16), default="password", server_default="password"
    )
    created_at: Mapped[datetime] = mapped_column(default=_now)
    # "admin" when the user's groups at the identity provider say so. Kept apart from ``role``,
    # which an admin sets by hand; the higher of the two counts.
    group_role: Mapped[str | None] = mapped_column(String(16))
    # For accounts of an identity provider: how long its last answer counts. After that neither
    # sessions nor API tokens work until the next sign-in. None: no end.
    access_until: Mapped[datetime | None]

    @property
    def effective_role(self) -> Literal["admin", "user"]:
        return "admin" if "admin" in (self.role, self.group_role) else "user"

    @property
    def external(self) -> bool:
        """Whether a company identity provider vouches for this account (ADR 0031)."""
        return self.auth_provider in ("oidc", "saml", "ldap")

    @property
    def types_password(self) -> bool:
        """Whether signing in means typing a password into KubeiQ: ours or the directory's."""
        return self.password_hash is not None or self.auth_provider == "ldap"


class AuthSession(Base):
    """A signed-in browser. Only a hash of the cookie token is stored."""

    __tablename__ = "auth_sessions"

    token_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    org_id: Mapped[str] = mapped_column(String(64), default=DEFAULT_ORG, server_default=DEFAULT_ORG)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    created_at: Mapped[datetime] = mapped_column(default=_now)
    expires_at: Mapped[datetime]
    # Two-factor is required and this user has none yet: the session can only set it up (ADR 0022)
    setup_only: Mapped[bool] = mapped_column(default=False, server_default=false())


class TwoFactor(Base):
    """A user's authenticator app (ADR 0022). No row, or no ``confirmed_at``: two-factor is off."""

    __tablename__ = "two_factor"

    user_id: Mapped[str] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    org_id: Mapped[str] = mapped_column(String(64), default=DEFAULT_ORG)
    secret: Mapped[str] = mapped_column(String(255))  # encrypted (settings/crypto.py)
    created_at: Mapped[datetime] = mapped_column(default=_now)
    confirmed_at: Mapped[datetime | None]  # when the first code matched
    last_step: Mapped[int] = mapped_column(BigInteger, default=0)  # the newest used code's time
    failures: Mapped[int] = mapped_column(default=0)  # wrong codes in a row
    locked_until: Mapped[datetime | None]


class BackupCode(Base):
    """A one-time code for a lost device. Only a hash is stored; using one deletes it."""

    __tablename__ = "backup_codes"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    org_id: Mapped[str] = mapped_column(String(64), default=DEFAULT_ORG)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    code_hash: Mapped[str] = mapped_column(String(64))


class SignInChallenge(Base):
    """A sign-in that passed the first step and waits for a code. Not a session."""

    __tablename__ = "sign_in_challenges"

    token_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    org_id: Mapped[str] = mapped_column(String(64), default=DEFAULT_ORG)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    created_at: Mapped[datetime] = mapped_column(default=_now)
    expires_at: Mapped[datetime]


class ApiToken(Base):
    """A personal API token (ADR 0018). Acts as its user, reads only. Only a hash is stored."""

    __tablename__ = "api_tokens"
    __table_args__ = (
        UniqueConstraint("token_hash", name="uq_api_tokens_hash"),
        UniqueConstraint("user_id", "name", name="uq_api_tokens_user_name"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    org_id: Mapped[str] = mapped_column(String(64), default=DEFAULT_ORG)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    name: Mapped[str] = mapped_column(String(64))
    token_hash: Mapped[str] = mapped_column(String(64))
    hint: Mapped[str] = mapped_column(String(8))  # the last characters, to tell tokens apart
    scope: Mapped[str] = mapped_column(String(16), default="read")  # the only scope there is
    created_at: Mapped[datetime] = mapped_column(default=_now)
    expires_at: Mapped[datetime | None]  # None: never
    last_used_at: Mapped[datetime | None]


class ReportShare(Base):
    """A public link to an incident report (ADR 0029): a cleaned copy of the report and the hash
    of the token that opens it. It works only while its creator may read the investigation."""

    __tablename__ = "report_shares"
    __table_args__ = (
        UniqueConstraint("token_hash", name="uq_report_shares_hash"),
        Index("ix_report_shares_user", "user_id"),
        Index("ix_report_shares_expires", "expires_at"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    org_id: Mapped[str] = mapped_column(String(64), default=DEFAULT_ORG)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    cluster_id: Mapped[str] = mapped_column(String(255))
    namespace: Mapped[str | None] = mapped_column(String(255))  # of the investigation
    investigation_id: Mapped[str] = mapped_column(String(36))
    incident_id: Mapped[str | None] = mapped_column(String(512))  # None: the whole investigation
    title: Mapped[str] = mapped_column(String(255))
    token_hash: Mapped[str] = mapped_column(String(64))
    report: Mapped[dict[str, Any]]
    created_at: Mapped[datetime] = mapped_column(default=_now)
    expires_at: Mapped[datetime]
    last_opened_at: Mapped[datetime | None]


class Project(Base):
    """Access boundary: which clusters and namespaces its members can use."""

    __tablename__ = "projects"
    __table_args__ = (UniqueConstraint("org_id", "name", name="uq_projects_org_name"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    org_id: Mapped[str] = mapped_column(String(64), default=DEFAULT_ORG, index=True)
    name: Mapped[str] = mapped_column(String(64))
    description: Mapped[str | None] = mapped_column(Text)
    # [{"cluster_id": "...", "namespaces": ["shop", "payments"]}]; empty namespaces = all
    scopes: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    created_at: Mapped[datetime] = mapped_column(default=_now)


class ProjectMember(Base):
    __tablename__ = "project_members"

    project_id: Mapped[str] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), primary_key=True
    )
    user_id: Mapped[str] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), primary_key=True, index=True
    )
    org_id: Mapped[str] = mapped_column(String(64), default=DEFAULT_ORG, server_default=DEFAULT_ORG)
    # "viewer", "editor", or the id of a custom role
    role: Mapped[str] = mapped_column(String(16), default="viewer")


class CustomRole(Base):
    """A project role an admin made from permissions (ADR 0036). Its id fits where the names of
    the built-in roles go, and is never used again: a membership of a role that is gone gives
    nothing."""

    __tablename__ = "roles"
    __table_args__ = (UniqueConstraint("org_id", "name", name="uq_roles_org_name"),)

    id: Mapped[str] = mapped_column(
        String(16), primary_key=True, default=lambda: f"r-{uuid.uuid4().hex[:14]}"
    )
    org_id: Mapped[str] = mapped_column(String(64), default=DEFAULT_ORG)
    name: Mapped[str] = mapped_column(String(40))
    permissions: Mapped[list[str]] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(default=_now)
    updated_at: Mapped[datetime] = mapped_column(default=_now, onupdate=_now)


class GroupMembership(Base):
    """A project role that comes from the user's groups at the identity provider. Replaced at
    each sign-in; ``ProjectMember`` holds what an admin set by hand. All of them count, and
    several groups can give several roles in one project."""

    __tablename__ = "group_memberships"

    project_id: Mapped[str] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), primary_key=True
    )
    user_id: Mapped[str] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), primary_key=True, index=True
    )
    org_id: Mapped[str] = mapped_column(String(64), default=DEFAULT_ORG)
    role: Mapped[str] = mapped_column(String(16), primary_key=True)  # as in ProjectMember


class ExternalIdentity(Base):
    """Which person at an identity provider a user is: the provider's own stable id for them,
    never their email or name, which can pass to someone else."""

    __tablename__ = "external_identities"
    __table_args__ = (
        UniqueConstraint("org_id", "issuer", "subject", name="uq_external_identities_subject"),
    )

    user_id: Mapped[str] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    org_id: Mapped[str] = mapped_column(String(64), default=DEFAULT_ORG)
    issuer: Mapped[str] = mapped_column(String(512))  # "oidc:https://login.example.com"
    subject: Mapped[str] = mapped_column(String(256))
    created_at: Mapped[datetime] = mapped_column(default=_now)
    # Set while an admin has not yet confirmed that this person is the one an admin invitation
    # was meant for (ADR 0039): what the provider calls them. Nobody signs in through it until
    # then. None: nothing to confirm.
    pending: Mapped[str | None] = mapped_column(String(512))
    # How the address of the invitation was matched at the first sign-in: "verified" by the
    # provider, or through one of the two switches an admin turned on, "unstated" or "username".
    # None: not by invitation (groups, or an account its owner connected).
    matched_by: Mapped[str | None] = mapped_column(String(16))


class RefusedIdentity(Base):
    """Someone at the identity provider who took an invitation and of whom an admin said "not
    them". They do not get this invitation again. Gone with the invitation."""

    __tablename__ = "refused_identities"

    user_id: Mapped[str] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    issuer: Mapped[str] = mapped_column(String(512), primary_key=True)
    subject: Mapped[str] = mapped_column(String(256), primary_key=True)
    org_id: Mapped[str] = mapped_column(String(64), default=DEFAULT_ORG)
    created_at: Mapped[datetime] = mapped_column(default=_now)


class SignInTicket(Base):
    """A verified answer of an identity provider that waits for the browser that asked. The row
    stays until it expires, so the same answer is never taken twice."""

    __tablename__ = "sign_in_tickets"

    request_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    org_id: Mapped[str] = mapped_column(String(64), default=DEFAULT_ORG)
    payload: Mapped[str | None] = mapped_column(Text)  # encrypted; None once used
    expires_at: Mapped[datetime] = mapped_column(index=True)


class AuditEvent(Base):
    """Who did what: sign-ins, settings and access changes, and every change to a cluster."""

    __tablename__ = "audit_events"
    # SQLite would use the numbers of deleted rows again, and the audit stream (ee/) remembers
    # its place by number.
    __table_args__ = (
        Index("ix_audit_org_created", "org_id", "created_at"),
        {"sqlite_autoincrement": True},
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    org_id: Mapped[str] = mapped_column(String(64), default=DEFAULT_ORG)
    created_at: Mapped[datetime] = mapped_column(default=_now)
    username: Mapped[str] = mapped_column(String(254))  # as wide as users.username (an email)
    action: Mapped[str] = mapped_column(String(64))  # e.g. "auth.login", "k8s.scale"
    target: Mapped[str | None] = mapped_column(String(512))
    cluster_id: Mapped[str | None] = mapped_column(String(255))
    namespace: Mapped[str | None] = mapped_column(String(255))
    detail: Mapped[str | None] = mapped_column(Text)
    ok: Mapped[bool] = mapped_column(default=True)


class AlertState(Base):
    """What the alert engine remembers between rounds, so a restart neither re-sends an alert
    nor forgets to say it is resolved.

    ``kind`` is "pending" (seen failing, not yet long enough to alert), "firing" (sent, or
    waiting for quiet hours to end) or "event" (a warning event already alerted on).
    """

    __tablename__ = "alert_states"

    org_id: Mapped[str] = mapped_column(String(64), default=DEFAULT_ORG, primary_key=True)
    kind: Mapped[str] = mapped_column(String(16), primary_key=True)
    key: Mapped[str] = mapped_column(String(512), primary_key=True)
    alert: Mapped[dict[str, Any] | None]
    since: Mapped[datetime] = mapped_column(default=_now)
    last_sent: Mapped[datetime | None]


class AlertOutbox(Base):
    """A message to the notification channels that is said once (a finished scan's new findings),
    kept until it could go out: quiet hours, a channel that is down (notifications/outbox.py)."""

    __tablename__ = "alert_outbox"

    org_id: Mapped[str] = mapped_column(String(64), primary_key=True, default=DEFAULT_ORG)
    key: Mapped[str] = mapped_column(String(255), primary_key=True)
    alert: Mapped[dict[str, Any]]
    created_at: Mapped[datetime] = mapped_column(default=_now)
    sent_at: Mapped[datetime | None]


class WatchIncident(Base):
    """A problem Watch found and follows: open while scans keep seeing it, resolved when a scan
    no longer does. One open incident per workload; when it comes back, a new row."""

    __tablename__ = "watch_incidents"
    __table_args__ = (
        Index("ix_watch_incidents_open", "org_id", "status", "cluster_id"),
        Index("ix_watch_incidents_seen", "org_id", "last_seen"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    org_id: Mapped[str] = mapped_column(String(64), default=DEFAULT_ORG)
    cluster_id: Mapped[str] = mapped_column(String(255))
    namespace: Mapped[str | None] = mapped_column(String(255))
    workload: Mapped[str] = mapped_column(String(512))  # ref, e.g. "Deployment/shop/payment"
    type: Mapped[str] = mapped_column(String(64))  # e.g. "CrashLoopBackOff"
    severity: Mapped[str] = mapped_column(String(16))
    title: Mapped[str] = mapped_column(String(512))
    root_cause: Mapped[str] = mapped_column(Text)
    command: Mapped[str | None] = mapped_column(Text)  # the first fix command
    source: Mapped[str] = mapped_column(String(8), default="rules")  # "rules" or "ai"
    status: Mapped[str] = mapped_column(String(16), default="open")  # "open" or "resolved"
    first_seen: Mapped[datetime] = mapped_column(default=_now)
    last_seen: Mapped[datetime] = mapped_column(default=_now)
    resolved_at: Mapped[datetime | None]
    # How many times this workload had this problem in the week before, plus this one.
    recurrence: Mapped[int] = mapped_column(Integer, default=1)
    diagnosis: Mapped[dict[str, Any] | None]


class RegistryCredential(Base):
    """A private image registry and how security scans sign in to it (ADR 0032)."""

    __tablename__ = "registry_credentials"
    __table_args__ = (UniqueConstraint("org_id", "host", name="uq_registry_credentials_org_host"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    org_id: Mapped[str] = mapped_column(String(64), default=DEFAULT_ORG)
    host: Mapped[str] = mapped_column(String(255))
    username: Mapped[str] = mapped_column(String(255))
    password: Mapped[str] = mapped_column(Text)  # encrypted
    created_by: Mapped[str] = mapped_column(String(254))
    created_at: Mapped[datetime] = mapped_column(default=_now)
    updated_at: Mapped[datetime] = mapped_column(default=_now)


class AlertSource(Base):
    """A tool that may deliver alerts (ADR 0024): what its alerts may be about and how their
    labels are read. Only a hash of its secret is stored; it opens nothing but the intake."""

    __tablename__ = "alert_sources"
    __table_args__ = (UniqueConstraint("org_id", "name", name="uq_alert_sources_org_name"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    org_id: Mapped[str] = mapped_column(String(64), default=DEFAULT_ORG)
    name: Mapped[str] = mapped_column(String(64))
    kind: Mapped[str] = mapped_column(String(16))  # alertmanager, pagerduty, opsgenie, falco
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    secret_hash: Mapped[str] = mapped_column(String(64))
    hint: Mapped[str] = mapped_column(String(8))  # the secret's last characters
    # What PagerDuty signs with; KubeiQ needs the value to check, so it is encrypted, not hashed.
    signing_secret: Mapped[str | None] = mapped_column(Text)
    scopes: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)  # like Project.scopes
    mapping: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    use_model: Mapped[bool] = mapped_column(Boolean, default=False)
    created_by: Mapped[str] = mapped_column(String(254))
    created_at: Mapped[datetime] = mapped_column(default=_now)
    last_used_at: Mapped[datetime | None]
    last_refused_at: Mapped[datetime | None]
    last_refusal: Mapped[str | None] = mapped_column(String(255))


class IntakeAlert(Base):
    """An alert a source delivered, one row per alert however often it is sent again. Texts are
    cleaned and redacted before they get here (intake/senders.py)."""

    __tablename__ = "intake_alerts"
    __table_args__ = (
        UniqueConstraint("source_id", "key", name="uq_intake_alerts_key"),
        Index("ix_intake_alerts_seen", "org_id", "last_seen"),
        Index("ix_intake_alerts_state", "state"),
        Index("ix_intake_alerts_investigation", "investigation_id"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    org_id: Mapped[str] = mapped_column(String(64), default=DEFAULT_ORG)
    source_id: Mapped[str] = mapped_column(ForeignKey("alert_sources.id", ondelete="CASCADE"))
    key: Mapped[str] = mapped_column(String(64))  # hash of the sender's id for it
    title: Mapped[str] = mapped_column(String(255))
    summary: Mapped[str | None] = mapped_column(Text)
    severity: Mapped[str | None] = mapped_column(String(32))
    labels: Mapped[dict[str, Any]]
    status: Mapped[str] = mapped_column(String(16))  # firing or resolved, as the sender says
    state: Mapped[str] = mapped_column(String(16))  # what KubeiQ did with it (intake/models.py)
    reason: Mapped[str | None] = mapped_column(Text)
    event_at: Mapped[datetime]  # the sender's time of the last change; older messages are stale
    first_seen: Mapped[datetime] = mapped_column(default=_now)  # of this firing
    last_seen: Mapped[datetime] = mapped_column(default=_now)
    resolved_at: Mapped[datetime | None]
    count: Mapped[int] = mapped_column(Integer, default=1)
    cluster_id: Mapped[str | None] = mapped_column(String(512))
    namespace: Mapped[str | None] = mapped_column(String(255))
    target_kind: Mapped[str | None] = mapped_column(String(32))
    target: Mapped[str | None] = mapped_column(String(255))
    workload: Mapped[str | None] = mapped_column(String(512))  # the diagnosed one
    root_cause: Mapped[str | None] = mapped_column(Text)
    investigation_id: Mapped[str | None] = mapped_column(String(36))
    incident_id: Mapped[str | None] = mapped_column(String(36))  # Watch's, when it has one
    investigated_at: Mapped[datetime | None]
    # The diagnosis sent to the channels: when, under which alert key, and the words, so the same
    # text coming back is recognised.
    posted_at: Mapped[datetime | None]
    posted_key: Mapped[str | None] = mapped_column(String(1024))
    posted_title: Mapped[str | None] = mapped_column(Text)
    # A security event from Falco, not a broken workload: never investigated by Cluster Doctor.
    runtime: Mapped[bool] = mapped_column(Boolean, default=False)
    events: Mapped[list[dict[str, Any]] | None] = mapped_column(JSON)  # what it said: first, latest
    # What the model made of a runtime alert, when the source allows it (intake/triage.py).
    triage_state: Mapped[str | None] = mapped_column(String(16))  # running|done|failed
    triage: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    triaged_at: Mapped[datetime | None]


class ChangeState(Base):
    """What the change journal last saw of an object (ADR 0019): names, redacted text and keyed
    fingerprints, never a value that may be secret. The row with an empty ``ref`` is the
    cluster's own: when it was last recorded."""

    __tablename__ = "change_states"

    org_id: Mapped[str] = mapped_column(String(64), default=DEFAULT_ORG, primary_key=True)
    cluster_id: Mapped[str] = mapped_column(String(255), primary_key=True)
    ref: Mapped[str] = mapped_column(String(512), primary_key=True)
    version: Mapped[str] = mapped_column(String(128))  # uid and generation or resourceVersion
    data: Mapped[dict[str, Any]]
    first_seen: Mapped[datetime] = mapped_column(default=_now)
    seen_at: Mapped[datetime] = mapped_column(default=_now)


class ChangeEntry(Base):
    """One meaningful change of an object, kept ``KUBEIQ_CHANGE_JOURNAL_DAYS``."""

    __tablename__ = "change_entries"
    __table_args__ = (Index("ix_change_entries_cluster_at", "cluster_id", "at"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    org_id: Mapped[str] = mapped_column(String(64), default=DEFAULT_ORG)
    cluster_id: Mapped[str] = mapped_column(String(255))
    namespace: Mapped[str | None] = mapped_column(String(255))  # None: a cluster-wide object
    ref: Mapped[str] = mapped_column(String(512))
    at: Mapped[datetime]
    data: Mapped[dict[str, Any]]


class IncidentMemory(Base):
    """How one incident ended (ADR 0025), found again by its signature. ``namespace`` decides who
    may see it; the changes inside carry their own. Read it only through ``memory.service``."""

    __tablename__ = "incident_memories"
    __table_args__ = (
        UniqueConstraint("incident_id", name="uq_incident_memories_incident"),
        Index("ix_incident_memories_signature", "cluster_id", "signature"),
        Index("ix_incident_memories_pattern", "pattern"),
        Index("ix_incident_memories_resolved", "resolved_at"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    org_id: Mapped[str] = mapped_column(String(64), default=DEFAULT_ORG)
    cluster_id: Mapped[str] = mapped_column(String(255))
    namespace: Mapped[str | None] = mapped_column(String(255))
    workload: Mapped[str] = mapped_column(String(512))
    signature: Mapped[str] = mapped_column(String(64))  # this problem on this workload
    pattern: Mapped[str] = mapped_column(String(64))  # this problem on a workload of this name
    type: Mapped[str] = mapped_column(String(64))
    reason: Mapped[str] = mapped_column(Text)  # what the signature was made of
    incident_id: Mapped[str] = mapped_column(String(36))  # the Watch incident, gone after 30 days
    started_at: Mapped[datetime]
    resolved_at: Mapped[datetime]
    outcome: Mapped[str] = mapped_column(String(16))  # "fixed", "changed", "removed", "unknown"
    came_back: Mapped[bool] = mapped_column(default=False)  # within the hour
    steps: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    note: Mapped[str | None] = mapped_column(Text)  # written by a person: untrusted, redacted
    note_by: Mapped[str | None] = mapped_column(String(254))
    note_at: Mapped[datetime | None]


class AIConclusion(Base):
    """What a model concluded about a problem the rules could not explain (ADR 0025). The ones
    that keep coming back are shown to admins as candidates for new rules."""

    __tablename__ = "ai_conclusions"
    __table_args__ = (
        UniqueConstraint("source_id", "signature", name="uq_ai_conclusions_source"),
        Index("ix_ai_conclusions_signature", "cluster_id", "signature"),
        Index("ix_ai_conclusions_at", "at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    org_id: Mapped[str] = mapped_column(String(64), default=DEFAULT_ORG)
    cluster_id: Mapped[str] = mapped_column(String(255))
    namespace: Mapped[str | None] = mapped_column(String(255))
    workload: Mapped[str] = mapped_column(String(512))
    signature: Mapped[str] = mapped_column(String(64))
    type: Mapped[str] = mapped_column(String(64))
    reason: Mapped[str] = mapped_column(Text)
    source_id: Mapped[str] = mapped_column(String(36))  # the investigation or Watch incident
    occasion: Mapped[str] = mapped_column(String(36))  # the same time of the problem: counted once
    at: Mapped[datetime] = mapped_column(default=_now)
    data: Mapped[dict[str, Any]]  # redacted: conclusion, fix, evidence, confidence
    dismissed: Mapped[bool] = mapped_column(default=False)


class AIConnection(Base):
    """A saved way to reach an AI model: provider, endpoint, model and key (ADR 0026)."""

    __tablename__ = "ai_connections"
    __table_args__ = (UniqueConstraint("org_id", "name", name="uq_ai_connections_name"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    org_id: Mapped[str] = mapped_column(String(64), default=DEFAULT_ORG)
    name: Mapped[str] = mapped_column(String(60))
    provider: Mapped[str] = mapped_column(String(32))
    model: Mapped[str] = mapped_column(Text)
    api_base: Mapped[str | None] = mapped_column(Text)
    api_version: Mapped[str | None] = mapped_column(Text)
    api_key: Mapped[str | None] = mapped_column(Text)  # encrypted
    created_at: Mapped[datetime] = mapped_column(default=_now)


class MetricsSourceRow(Base):
    """Where a cluster's Prometheus-compatible metrics are (ADR 0042). One per cluster."""

    __tablename__ = "metrics_sources"

    org_id: Mapped[str] = mapped_column(String(64), primary_key=True, default=DEFAULT_ORG)
    cluster_id: Mapped[str] = mapped_column(String(512), primary_key=True)
    config: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)  # metrics.MetricsConfig
    secret: Mapped[str | None] = mapped_column(Text)  # a token or password, encrypted
    updated_at: Mapped[datetime] = mapped_column(default=_now)
    updated_by: Mapped[str | None] = mapped_column(String(254))


class ModelUsage(Base):
    """What the models used per day: the daily caps count here."""

    __tablename__ = "model_usage"

    org_id: Mapped[str] = mapped_column(String(64), default=DEFAULT_ORG, primary_key=True)
    day: Mapped[str] = mapped_column(String(10), primary_key=True)  # UTC date, "2026-12-21"
    calls: Mapped[int] = mapped_column(Integer, default=0)
    prompt_tokens: Mapped[int] = mapped_column(Integer, default=0)
    completion_tokens: Mapped[int] = mapped_column(Integer, default=0)
    cost: Mapped[float] = mapped_column(Float, default=0, server_default="0")  # US dollars
    # Tokens whose price is not known, so they are missing from ``cost``.
    unpriced_tokens: Mapped[int] = mapped_column(Integer, default=0, server_default="0")


class ModelUsageDetail(Base):
    """The same per connection, model and kind of task, for showing where it went."""

    __tablename__ = "model_usage_details"

    org_id: Mapped[str] = mapped_column(String(64), default=DEFAULT_ORG, primary_key=True)
    day: Mapped[str] = mapped_column(String(10), primary_key=True)
    connection_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    task: Mapped[str] = mapped_column(String(32), primary_key=True)
    model: Mapped[str] = mapped_column(String(255), primary_key=True)
    connection: Mapped[str] = mapped_column(String(60))  # its name then; it may be gone now
    calls: Mapped[int] = mapped_column(Integer, default=0)
    fallbacks: Mapped[int] = mapped_column(Integer, default=0)  # answered in another's place
    prompt_tokens: Mapped[int] = mapped_column(Integer, default=0)
    completion_tokens: Mapped[int] = mapped_column(Integer, default=0)
    cost: Mapped[float] = mapped_column(Float, default=0)
    unpriced_tokens: Mapped[int] = mapped_column(Integer, default=0)


class ModelHold(Base):
    """What a model call that is running now may use, set aside from the day's caps so that
    calls at the same moment cannot pass them together. Gone when the call ends."""

    __tablename__ = "model_holds"
    __table_args__ = (Index("ix_model_holds_day", "org_id", "day"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    org_id: Mapped[str] = mapped_column(String(64), default=DEFAULT_ORG)
    day: Mapped[str] = mapped_column(String(10))
    tokens: Mapped[int] = mapped_column(Integer)
    cost: Mapped[float] = mapped_column(Float, default=0)
    expires_at: Mapped[datetime]  # a call cut off by a restart must not hold the budget all day


class SecurityScan(Base):
    """One Cluster Security scan of a cluster (ADR 0016). ``summary`` holds the score inputs,
    counts, frameworks and how each scanner ran; the rows are in ``security_items``."""

    __tablename__ = "security_scans"
    __table_args__ = (
        Index("ix_security_scans_cluster", "cluster_id", "started_at"),
        # One scan of a cluster at a time, also when several KubeiQ processes share the database.
        Index(
            "uq_security_scans_running",
            "org_id",
            "cluster_id",
            unique=True,
            sqlite_where=text("status = 'running'"),
            postgresql_where=text("status = 'running'"),
        ),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    org_id: Mapped[str] = mapped_column(String(64), default=DEFAULT_ORG)
    cluster_id: Mapped[str] = mapped_column(String(512))
    status: Mapped[str] = mapped_column(String(16), default="running")  # running|completed|failed
    step: Mapped[str | None] = mapped_column(String(200))
    started_by: Mapped[str] = mapped_column(String(254))
    started_at: Mapped[datetime] = mapped_column(default=_now)
    finished_at: Mapped[datetime | None] = mapped_column()
    score: Mapped[int | None] = mapped_column(Integer)
    summary: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    error: Mapped[str | None] = mapped_column(Text)
    ai_summary: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    trigger: Mapped[str] = mapped_column(String(16), default="manual")  # manual|schedule
    heartbeat_at: Mapped[datetime | None]  # the process running it is alive (products/security)
    # False once only the score and the counts are left (products/security/service.py: prune).
    detailed: Mapped[bool] = mapped_column(Boolean, default=True)


class SecuritySchedule(Base):
    """When Cluster Security scans a cluster by itself. ``next_run_at`` is also the claim: the
    process that moves it on is the one that starts the scan."""

    __tablename__ = "security_schedules"

    org_id: Mapped[str] = mapped_column(String(64), primary_key=True, default=DEFAULT_ORG)
    cluster_id: Mapped[str] = mapped_column(String(512), primary_key=True)
    mode: Mapped[str] = mapped_column(String(16), default="off")  # off|hours|daily|weekly
    every: Mapped[int] = mapped_column(Integer, default=24)  # hours, for mode "hours"
    hour: Mapped[int] = mapped_column(Integer, default=2)  # in ``timezone``
    weekday: Mapped[int] = mapped_column(Integer, default=0)  # 0 is Monday
    timezone: Mapped[str] = mapped_column(String(64), default="UTC")
    next_run_at: Mapped[datetime | None]
    # Why the last time it was due no scan started, and when that was.
    note: Mapped[str | None] = mapped_column(Text)
    note_at: Mapped[datetime | None]
    updated_by: Mapped[str] = mapped_column(String(254))
    updated_at: Mapped[datetime] = mapped_column(default=_now)


class SecurityItem(Base):
    """A finding, vulnerability or framework control of a scan, in ranked order. ``namespace``
    is kept as a column so lists can be limited to the namespaces a user may see."""

    __tablename__ = "security_items"
    __table_args__ = (Index("ix_security_items_scan", "scan_id", "type", "position"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    org_id: Mapped[str] = mapped_column(String(64), default=DEFAULT_ORG)
    scan_id: Mapped[str] = mapped_column(ForeignKey("security_scans.id", ondelete="CASCADE"))
    type: Mapped[str] = mapped_column(String(16))  # finding|vulnerability|control|coverage|fixed
    position: Mapped[int] = mapped_column(Integer)
    namespace: Mapped[str | None] = mapped_column(String(253))
    severity: Mapped[str] = mapped_column(String(16))
    data: Mapped[dict[str, Any]] = mapped_column(JSON)


class AutofixPolicy(Base):
    """One kind of fix an admin allowed to run on its own in one project (ADR 0070). No row: a
    person applies it."""

    __tablename__ = "autofix_policies"
    __table_args__ = (
        UniqueConstraint("org_id", "project_id", "kind", name="uq_autofix_policies_kind"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    org_id: Mapped[str] = mapped_column(String(64), default=DEFAULT_ORG, index=True)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"))
    kind: Mapped[str] = mapped_column(String(32))  # a change type of detectors/changes.py
    mode: Mapped[str] = mapped_column(String(16), default="approval")  # "auto" or "approval"
    production: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    set_by: Mapped[str] = mapped_column(String(254))
    set_at: Mapped[datetime] = mapped_column(default=_now)


class AutofixRun(Base):
    """One fix KubeiQ considered making on its own, and how it ended (ADR 0070)."""

    __tablename__ = "autofix_runs"
    __table_args__ = (
        Index("ix_autofix_runs_workload", "org_id", "cluster_id", "workload", "created_at"),
        Index("ix_autofix_runs_status", "org_id", "status"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    org_id: Mapped[str] = mapped_column(String(64), default=DEFAULT_ORG)
    project_id: Mapped[str] = mapped_column(String(36))
    cluster_id: Mapped[str] = mapped_column(String(255))
    namespace: Mapped[str] = mapped_column(String(253))
    workload: Mapped[str] = mapped_column(String(512))  # "Deployment/shop/web"
    kind: Mapped[str] = mapped_column(String(32))
    problem: Mapped[str] = mapped_column(String(64))  # the rule's name for it
    summary: Mapped[str] = mapped_column(Text, default="")  # what the fix changes
    mode: Mapped[str] = mapped_column(String(16))
    production: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    # pending | running | applied | fixed | reverted | stuck | refused | rejected | expired | gone
    status: Mapped[str] = mapped_column(String(16), default="pending")
    detail: Mapped[str | None] = mapped_column(Text)
    investigation_id: Mapped[str | None] = mapped_column(String(36))
    fix_id: Mapped[str | None] = mapped_column(String(36))
    decided_by: Mapped[str | None] = mapped_column(String(254))  # who approved or rejected
    decided_at: Mapped[datetime | None] = mapped_column()
    created_at: Mapped[datetime] = mapped_column(default=_now)
    finished_at: Mapped[datetime | None] = mapped_column()
    # The exact change the rules proposed, as JSON: what an approver said yes to. A run applies
    # this change or nothing.
    change: Mapped[str | None] = mapped_column(Text)
    # When the process that runs it last said so. A run without a recent one was cut short.
    heartbeat_at: Mapped[datetime | None] = mapped_column()


class SupplySigner(Base):
    """Whose image signatures count, and for which repositories (ADR 0073). A public key or a
    keyless identity: neither is a secret."""

    __tablename__ = "supply_signers"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    org_id: Mapped[str] = mapped_column(String(64), default=DEFAULT_ORG, index=True)
    name: Mapped[str] = mapped_column(String(80))
    images: Mapped[str] = mapped_column(String(300))
    public_key: Mapped[str | None] = mapped_column(Text)
    identity: Mapped[str | None] = mapped_column(String(500))
    issuer: Mapped[str | None] = mapped_column(String(300))
    transparency_log: Mapped[bool] = mapped_column(Boolean, default=True, server_default=true())
    created_by: Mapped[str] = mapped_column(String(254))
    created_at: Mapped[datetime] = mapped_column(default=_now)


class SupplyCheck(Base):
    """The last signature check of one image running in a cluster."""

    __tablename__ = "supply_checks"
    __table_args__ = (Index("ix_supply_checks_cluster", "org_id", "cluster_id"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    org_id: Mapped[str] = mapped_column(String(64), default=DEFAULT_ORG)
    cluster_id: Mapped[str] = mapped_column(String(512))
    image: Mapped[str] = mapped_column(String(500))
    digest: Mapped[str | None] = mapped_column(String(80))
    state: Mapped[str] = mapped_column(String(16))
    signer: Mapped[str | None] = mapped_column(String(80))
    detail: Mapped[str | None] = mapped_column(Text)
    checked_at: Mapped[datetime] = mapped_column(default=_now)


class VexStatement(Base):
    """One statement of an uploaded OpenVEX document: a vulnerability, a product, a status."""

    __tablename__ = "vex_statements"
    __table_args__ = (Index("ix_vex_statements_vulnerability", "org_id", "vulnerability"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    org_id: Mapped[str] = mapped_column(String(64), default=DEFAULT_ORG)
    document: Mapped[str] = mapped_column(String(36))  # one upload
    document_name: Mapped[str] = mapped_column(String(300))
    author: Mapped[str] = mapped_column(String(200))
    vulnerability: Mapped[str] = mapped_column(String(64))
    product: Mapped[str] = mapped_column(String(500))
    status: Mapped[str] = mapped_column(String(24))
    justification: Mapped[str | None] = mapped_column(String(100))
    note: Mapped[str | None] = mapped_column(String(500))
    uploaded_by: Mapped[str] = mapped_column(String(254))
    created_at: Mapped[datetime] = mapped_column(default=_now)


class CostUsage(Base):
    """An hour of one container of a workload, measured by Cluster Cost (ADR 0060). ``series``
    stands for the namespace, kind, name and container, so the row has one short unique key."""

    __tablename__ = "cost_usage"
    __table_args__ = (
        UniqueConstraint("org_id", "cluster_id", "series", "hour", name="uq_cost_usage_hour"),
        Index("ix_cost_usage_cluster_hour", "cluster_id", "hour"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    org_id: Mapped[str] = mapped_column(String(64), default=DEFAULT_ORG)
    cluster_id: Mapped[str] = mapped_column(String(512))
    series: Mapped[str] = mapped_column(String(40))
    namespace: Mapped[str] = mapped_column(String(253))
    kind: Mapped[str] = mapped_column(String(64))
    name: Mapped[str] = mapped_column(String(253))
    container: Mapped[str] = mapped_column(String(253))
    hour: Mapped[datetime]
    samples: Mapped[int] = mapped_column(Integer, default=0)
    # Cores and bytes. A sample is the busiest pod of the workload (max) and their mean (sum).
    cpu_sum: Mapped[float] = mapped_column(Float, default=0)
    cpu_max: Mapped[float] = mapped_column(Float, default=0)
    memory_sum: Mapped[float] = mapped_column(Float, default=0)
    memory_max: Mapped[float] = mapped_column(Float, default=0)


class CostDaily(Base):
    """What a day cost, as far as KubeiQ saw it. ``scope`` is a namespace, or ``*`` for the whole
    cluster and ``*idle`` for what no workload was charged. ``hours`` says how much of the day was
    seen: a day KubeiQ was off for is short, never filled in."""

    __tablename__ = "cost_daily"

    org_id: Mapped[str] = mapped_column(String(64), primary_key=True, default=DEFAULT_ORG)
    cluster_id: Mapped[str] = mapped_column(String(512), primary_key=True)
    day: Mapped[str] = mapped_column(String(10), primary_key=True)  # YYYY-MM-DD, UTC
    scope: Mapped[str] = mapped_column(String(253), primary_key=True)
    cost: Mapped[float] = mapped_column(Float, default=0)
    hours: Mapped[float] = mapped_column(Float, default=0)
    currency: Mapped[str] = mapped_column(String(3), default="USD")


class CostBudget(Base):
    """A monthly amount for a cluster, or for one namespace of it (ADR 0064)."""

    __tablename__ = "cost_budgets"

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    org_id: Mapped[str] = mapped_column(String(64), default=DEFAULT_ORG, index=True)
    cluster_id: Mapped[str] = mapped_column(String(512), index=True)
    namespace: Mapped[str | None] = mapped_column(String(253))  # None: the whole cluster
    name: Mapped[str] = mapped_column(String(80))
    monthly: Mapped[float] = mapped_column(Float)
    currency: Mapped[str] = mapped_column(String(3), default="USD")
    created_by: Mapped[str] = mapped_column(String(255), default="")
    created_at: Mapped[datetime] = mapped_column(default=_now)


class CostChange(Base):
    """A right-sizing change KubeiQ made, from its review to how it ended (ADR 0063). The rows
    that were applied are the savings ledger."""

    __tablename__ = "cost_changes"

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    org_id: Mapped[str] = mapped_column(String(64), default=DEFAULT_ORG, index=True)
    cluster_id: Mapped[str] = mapped_column(String(512), index=True)
    namespace: Mapped[str] = mapped_column(String(253))
    kind: Mapped[str] = mapped_column(String(64))
    name: Mapped[str] = mapped_column(String(253))
    summary: Mapped[str] = mapped_column(String(500), default="")
    edits: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    ops: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)  # until it is applied
    status: Mapped[str] = mapped_column(String(16), default="review", index=True)
    monthly: Mapped[float] = mapped_column(Float, default=0)
    currency: Mapped[str] = mapped_column(String(3), default="USD")
    healthy_before: Mapped[bool] = mapped_column(default=True)
    username: Mapped[str] = mapped_column(String(255), default="")
    created_at: Mapped[datetime] = mapped_column(default=_now)
    applied_at: Mapped[datetime | None]
    watch_until: Mapped[datetime | None]
    ended_at: Mapped[datetime | None]
    ended_by: Mapped[str | None] = mapped_column(String(255))
    reason: Mapped[str | None] = mapped_column(String(500))
    # The pod template as KubeiQ left it: another rollout since then is not KubeiQ's to judge.
    template_hash: Mapped[str | None] = mapped_column(String(64))
    # Added up while the values hold and the workload runs, so it under-claims (ADR 0063).
    saved: Mapped[float] = mapped_column(Float, default=0, server_default="0")
    accrued_at: Mapped[datetime | None]


class CostSleep(Base):
    """A sleep schedule of one namespace (ADR 0065), and what KubeiQ holds at zero for it."""

    __tablename__ = "cost_sleeps"
    __table_args__ = (
        UniqueConstraint("org_id", "cluster_id", "namespace", name="uq_cost_sleeps_namespace"),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    org_id: Mapped[str] = mapped_column(String(64), default=DEFAULT_ORG, index=True)
    cluster_id: Mapped[str] = mapped_column(String(512), index=True)
    namespace: Mapped[str] = mapped_column(String(253))
    days: Mapped[list[int]] = mapped_column(JSON, default=list)  # awake on these; 0 is Monday
    wake_at: Mapped[str] = mapped_column(String(5))
    sleep_at: Mapped[str] = mapped_column(String(5))
    timezone: Mapped[str] = mapped_column(String(64), default="UTC")
    enabled: Mapped[bool] = mapped_column(default=True)
    state: Mapped[str] = mapped_column(String(8), default="awake")
    held: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    skipped: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    awake_until: Mapped[datetime | None]
    asleep_since: Mapped[datetime | None]
    hourly: Mapped[float] = mapped_column(Float, default=0)  # of the namespace as it fell asleep
    saved: Mapped[float] = mapped_column(Float, default=0)
    currency: Mapped[str] = mapped_column(String(3), default="USD")
    last_error: Mapped[str | None] = mapped_column(String(500))
    runs: Mapped[int] = mapped_column(Integer, default=0, server_default="0")  # times it slept
    # Up to when its saving was counted: only time KubeiQ saw the workloads at zero counts.
    counted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    username: Mapped[str] = mapped_column(String(255), default="")
    created_at: Mapped[datetime] = mapped_column(default=_now)


class CostLease(Base):
    """Who does one piece of Cluster Cost's background work right now. Several copies of the API
    may run; only the holder acts, and a holder that died is replaced when its time is up."""

    __tablename__ = "cost_leases"

    name: Mapped[str] = mapped_column(String(128), primary_key=True)
    org_id: Mapped[str] = mapped_column(String(64), default=DEFAULT_ORG)
    holder: Mapped[str] = mapped_column(String(64))
    until: Mapped[datetime]


class GitConnection(Base):
    """A GitHub or GitLab host and the token KubeiQ uses there (ADR 0051). The token is
    encrypted and write-only. ``owners`` lists the organisations, groups or repositories it is
    for; ``all_repositories`` is the other choice, for reading only. ``clusters`` (and
    ``namespaces``, when any are listed) say whose GitOps apps may use it: none listed means
    none. ``pull_requests`` says whether KubeiQ may open pull requests with it."""

    __tablename__ = "git_connections"
    __table_args__ = (UniqueConstraint("org_id", "name", name="uq_git_connections_org_name"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    org_id: Mapped[str] = mapped_column(String(64), default=DEFAULT_ORG, index=True)
    name: Mapped[str] = mapped_column(String(64))
    provider: Mapped[str] = mapped_column(String(16))  # github|gitlab
    host: Mapped[str] = mapped_column(String(253))
    token: Mapped[str] = mapped_column(Text)  # encrypted
    token_hint: Mapped[str] = mapped_column(String(8), default="")
    owners: Mapped[list[str]] = mapped_column(JSON, default=list)
    all_repositories: Mapped[bool] = mapped_column(Boolean, default=False)
    clusters: Mapped[list[str]] = mapped_column(JSON, default=list)
    namespaces: Mapped[list[str]] = mapped_column(JSON, default=list)
    pull_requests: Mapped[bool] = mapped_column(Boolean, default=False)
    login: Mapped[str | None] = mapped_column(String(80))
    created_by: Mapped[str] = mapped_column(String(254))
    created_at: Mapped[datetime] = mapped_column(default=_now)
    updated_at: Mapped[datetime] = mapped_column(default=_now)


class GitOpsTrust(Base):
    """The namespaces of one cluster whose Argo CD and Flux apps KubeiQ believes about what they
    deliver and from where (ADR 0050). No row: the tools' own namespaces."""

    __tablename__ = "gitops_trusted_namespaces"

    org_id: Mapped[str] = mapped_column(String(64), primary_key=True, default=DEFAULT_ORG)
    cluster_id: Mapped[str] = mapped_column(String(512), primary_key=True)
    namespaces: Mapped[list[str]] = mapped_column(JSON, default=list)
    updated_by: Mapped[str] = mapped_column(String(254))
    updated_at: Mapped[datetime] = mapped_column(default=_now)


class FixPullRequest(Base):
    """A pull request KubeiQ opened with a fix (ADR 0051), and what became of it."""

    __tablename__ = "fix_pull_requests"
    __table_args__ = (Index("ix_fix_pull_requests_incident", "investigation_id", "incident_id"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    org_id: Mapped[str] = mapped_column(String(64), default=DEFAULT_ORG, index=True)
    investigation_id: Mapped[str | None] = mapped_column(
        ForeignKey("investigations.id", ondelete="SET NULL")
    )
    incident_id: Mapped[str | None] = mapped_column(String(512))
    cluster_id: Mapped[str] = mapped_column(String(255))
    namespace: Mapped[str] = mapped_column(String(253))
    target: Mapped[str] = mapped_column(String(512))  # "Deployment/web"
    connection_id: Mapped[str | None] = mapped_column(String(36))
    provider: Mapped[str] = mapped_column(String(16))
    host: Mapped[str] = mapped_column(String(253))
    repo: Mapped[str] = mapped_column(String(512))
    number: Mapped[int] = mapped_column(Integer)
    url: Mapped[str] = mapped_column(Text)
    branch: Mapped[str] = mapped_column(String(255))
    base: Mapped[str] = mapped_column(String(255))
    path: Mapped[str] = mapped_column(Text)
    title: Mapped[str] = mapped_column(Text)
    summary: Mapped[str] = mapped_column(Text)
    user_id: Mapped[str | None] = mapped_column(String(36))
    username: Mapped[str] = mapped_column(String(254))
    automatic: Mapped[bool] = mapped_column(Boolean, default=False)
    state: Mapped[str] = mapped_column(String(16), default="open")  # open|merged|closed
    created_at: Mapped[datetime] = mapped_column(default=_now)
    checked_at: Mapped[datetime | None] = mapped_column()
    merged_at: Mapped[datetime | None] = mapped_column()


class RolloutCheck(Base):
    """A rollout of a workload and what KubeiQ concluded about it (ADR 0052)."""

    __tablename__ = "rollout_checks"
    __table_args__ = (
        UniqueConstraint(
            "org_id", "cluster_id", "workload", "at", name="uq_rollout_checks_rollout"
        ),
        Index("ix_rollout_checks_cluster_at", "org_id", "cluster_id", "at"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    org_id: Mapped[str] = mapped_column(String(64), default=DEFAULT_ORG)
    cluster_id: Mapped[str] = mapped_column(String(255))
    namespace: Mapped[str] = mapped_column(String(255))
    workload: Mapped[str] = mapped_column(String(512))  # "Deployment/shop/web"
    at: Mapped[datetime]
    verdict: Mapped[str] = mapped_column(String(16), default="watching")
    detail: Mapped[str | None] = mapped_column(Text)
    change: Mapped[dict[str, Any]]  # the journal's Change, with its source
    failing_before: Mapped[bool] = mapped_column(Boolean, default=False)
    commented: Mapped[bool] = mapped_column(Boolean, default=False)
    decided_at: Mapped[datetime | None]
    created_at: Mapped[datetime] = mapped_column(default=_now)


class LogSource(Base):
    """A log store an admin connected (ADR 0056): where it is, how to sign in, which clusters
    it covers and how pods are named there. The secret is encrypted and never read back."""

    __tablename__ = "log_sources"
    __table_args__ = (UniqueConstraint("org_id", "name", name="uq_log_sources_org_name"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    org_id: Mapped[str] = mapped_column(String(64), default=DEFAULT_ORG, index=True)
    name: Mapped[str] = mapped_column(String(80))
    kind: Mapped[str] = mapped_column(String(16))  # loki|elasticsearch|opensearch
    url: Mapped[str] = mapped_column(String(2000))
    auth: Mapped[str] = mapped_column(String(16), default="none")  # none|basic|bearer
    username: Mapped[str | None] = mapped_column(String(255))
    secret: Mapped[str | None] = mapped_column(Text)  # encrypted password or token
    tenant: Mapped[str | None] = mapped_column(String(150))
    index_pattern: Mapped[str | None] = mapped_column(String(1300))
    clusters: Mapped[list[str]] = mapped_column(JSON, default=list)  # empty: every cluster
    fields: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    cluster_field: Mapped[str | None] = mapped_column(String(255))
    cluster_value: Mapped[str | None] = mapped_column(String(253))  # rows from before the map
    # The cluster label's value per cluster id. NULL: saved before values were kept per cluster.
    cluster_values: Mapped[dict[str, str] | None] = mapped_column(JSON, default=None)
    ca_cert: Mapped[str | None] = mapped_column(Text)
    created_by: Mapped[str] = mapped_column(String(254))
    created_at: Mapped[datetime] = mapped_column(default=_now)
    updated_at: Mapped[datetime] = mapped_column(default=_now)


class ChangeProposal(Base):
    """A change an AI tool proposed over MCP for a person to review (ADR 0054). It changes
    nothing by itself: a signed-in person turns it into an Apply Fix review, or rejects it."""

    __tablename__ = "change_proposals"
    __table_args__ = (
        Index("ix_change_proposals_incident", "investigation_id", "incident_id"),
        Index("ix_change_proposals_status", "org_id", "status", "created_at"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    org_id: Mapped[str] = mapped_column(String(64), default=DEFAULT_ORG)
    investigation_id: Mapped[str] = mapped_column(
        ForeignKey("investigations.id", ondelete="CASCADE")
    )
    incident_id: Mapped[str] = mapped_column(String(512))
    cluster_id: Mapped[str] = mapped_column(String(255))
    namespace: Mapped[str] = mapped_column(String(253))
    target: Mapped[str] = mapped_column(String(512))  # "deployments/web", as in the activity log
    change: Mapped[dict[str, Any]] = mapped_column(JSON)  # a typed change, never a command
    summary: Mapped[str] = mapped_column(Text)  # KubeiQ's words for the change, from the plan
    reason: Mapped[str] = mapped_column(Text, default="")  # the AI tool's words: untrusted text
    user_id: Mapped[str] = mapped_column(String(36))  # whose token proposed it
    username: Mapped[str] = mapped_column(String(254))
    via: Mapped[str] = mapped_column(String(128))  # the token or connected tool it came through
    status: Mapped[str] = mapped_column(String(16), default="open")  # open | applied | rejected
    fix_id: Mapped[str | None] = mapped_column(String(36))  # the review or fix made from it
    decided_by: Mapped[str | None] = mapped_column(String(254))
    decided_at: Mapped[datetime | None] = mapped_column()
    created_at: Mapped[datetime] = mapped_column(default=_now)
    expires_at: Mapped[datetime] = mapped_column()


class OAuthClient(Base):
    """An AI tool registered to ask people for access to the MCP server (ADR 0054). A public
    client: it has no secret, and PKCE protects the exchange."""

    __tablename__ = "oauth_clients"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    org_id: Mapped[str] = mapped_column(String(64), default=DEFAULT_ORG)
    name: Mapped[str] = mapped_column(String(64))  # what the tool calls itself: untrusted text
    redirect_uris: Mapped[list[str]] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(default=_now)
    last_used_at: Mapped[datetime | None] = mapped_column()


class OAuthCode(Base):
    """An authorization code: one use, one minute, kept as a hash, bound to the client, the
    redirect address and the PKCE challenge it was asked with."""

    __tablename__ = "oauth_codes"
    __table_args__ = (UniqueConstraint("code_hash", name="uq_oauth_codes_hash"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    org_id: Mapped[str] = mapped_column(String(64), default=DEFAULT_ORG)
    code_hash: Mapped[str] = mapped_column(String(64))
    client_id: Mapped[str] = mapped_column(ForeignKey("oauth_clients.id", ondelete="CASCADE"))
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    redirect_uri: Mapped[str] = mapped_column(String(2048))
    challenge: Mapped[str] = mapped_column(String(128))  # S256
    # Set when the code is used. Seeing the code again ends the connection it made.
    used_grant_id: Mapped[str | None] = mapped_column(String(36))
    created_at: Mapped[datetime] = mapped_column(default=_now)
    expires_at: Mapped[datetime] = mapped_column()


class OAuthGrant(Base):
    """One person's connection of one AI tool: the access token in use and the refresh token
    that renews it, both as hashes. Read-only like a personal API token, and only for MCP."""

    __tablename__ = "oauth_grants"
    __table_args__ = (
        UniqueConstraint("access_hash", name="uq_oauth_grants_access"),
        UniqueConstraint("refresh_hash", name="uq_oauth_grants_refresh"),
        Index("ix_oauth_grants_user", "user_id"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    org_id: Mapped[str] = mapped_column(String(64), default=DEFAULT_ORG)
    client_id: Mapped[str] = mapped_column(ForeignKey("oauth_clients.id", ondelete="CASCADE"))
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    client_name: Mapped[str] = mapped_column(String(64))  # as the person saw it when agreeing
    returns_to: Mapped[str | None] = mapped_column(String(300))  # "this computer", "claude.ai"
    access_hash: Mapped[str] = mapped_column(String(64))
    access_expires_at: Mapped[datetime] = mapped_column()
    refresh_hash: Mapped[str] = mapped_column(String(64))
    # The refresh token before the last renewal: seeing it again means a copy was stolen.
    previous_refresh_hash: Mapped[str | None] = mapped_column(String(64))
    # Hash of the part every refresh token of this connection starts with: any older one that
    # comes back is recognised by it, however many renewals ago it was replaced.
    family_hash: Mapped[str | None] = mapped_column(String(64), index=True)
    created_at: Mapped[datetime] = mapped_column(default=_now)
    expires_at: Mapped[datetime] = mapped_column()  # the connection ends then, renewals too
    last_used_at: Mapped[datetime | None] = mapped_column()


class McpSource(Base):
    """An MCP server somebody else runs, whose ticked tools the agent may call (ADR 0055)."""

    __tablename__ = "mcp_sources"
    __table_args__ = (UniqueConstraint("org_id", "name", name="uq_mcp_sources_name"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    org_id: Mapped[str] = mapped_column(String(64), default=DEFAULT_ORG)
    name: Mapped[str] = mapped_column(String(60))
    url: Mapped[str] = mapped_column(String(2048))
    # A JSON object of header names and values, encrypted (settings/crypto). Write-only.
    headers: Mapped[str | None] = mapped_column(Text)
    header_names: Mapped[list[str] | None] = mapped_column(JSON)  # for showing
    enabled: Mapped[bool] = mapped_column(default=True)
    # What the agent may put in a call's arguments: "identifiers" (names, namespaces, kinds,
    # times and numbers) or "text" (anything, so also what was read in a cluster).
    argument_mode: Mapped[str] = mapped_column(
        String(16), default="identifiers", server_default="identifiers"
    )
    created_at: Mapped[datetime] = mapped_column(default=_now)
    checked_at: Mapped[datetime | None] = mapped_column()  # the last time its tools were listed
    problem: Mapped[str | None] = mapped_column(String(300))  # why that failed, in our words


class McpSourceTool(Base):
    """A tool of an MCP source, as last listed. Callable only while ``allowed`` and ``pin``
    equals ``seen``: the tool is still what the admin reviewed."""

    __tablename__ = "mcp_source_tools"
    __table_args__ = (UniqueConstraint("source_id", "name", name="uq_mcp_source_tools_name"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    org_id: Mapped[str] = mapped_column(String(64), default=DEFAULT_ORG)
    source_id: Mapped[str] = mapped_column(ForeignKey("mcp_sources.id", ondelete="CASCADE"))
    name: Mapped[str] = mapped_column(String(64))
    description: Mapped[str] = mapped_column(Text, default="")  # outside text, cleaned and cut
    schema: Mapped[str] = mapped_column(Text, default="{}")  # JSON, what arguments are checked by
    read_only: Mapped[bool] = mapped_column(default=False)  # the server's own claim
    seen: Mapped[str] = mapped_column(String(64))  # hash of what the server says now
    pin: Mapped[str | None] = mapped_column(String(64))  # hash of what was reviewed
    allowed: Mapped[bool] = mapped_column(default=False)
    changed: Mapped[bool] = mapped_column(default=False)  # was allowed, then became another tool


class SecurityAcceptance(Base):
    """Someone decided to live with a finding or a vulnerability until a date, and said why
    (ADR 0057). It is never deleted while it matters: ending one early is recorded on the row."""

    __tablename__ = "security_acceptances"
    __table_args__ = (Index("ix_security_acceptances_cluster", "org_id", "cluster_id"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    org_id: Mapped[str] = mapped_column(String(64), default=DEFAULT_ORG)
    cluster_id: Mapped[str] = mapped_column(String(512))
    kind: Mapped[str] = mapped_column(String(16))  # finding|vulnerability
    # Where it holds. None: a cluster-wide object, or an image wherever it runs in the cluster.
    namespace: Mapped[str | None] = mapped_column(String(253))
    # A finding: the object (both None: every object of the namespace) and the checks it had.
    target_kind: Mapped[str | None] = mapped_column(String(63))
    target_name: Mapped[str | None] = mapped_column(String(253))
    checks: Mapped[list[str]] = mapped_column(JSON, default=list)  # "tool:id"
    # A vulnerability: the CVE, and the image without its tag.
    vulnerability: Mapped[str | None] = mapped_column(String(100))
    image: Mapped[str | None] = mapped_column(String(500))
    severity: Mapped[str] = mapped_column(String(16))  # when accepted: a worse one comes back
    title: Mapped[str] = mapped_column(String(300))
    reason: Mapped[str] = mapped_column(Text)
    created_by: Mapped[str] = mapped_column(String(254))
    created_at: Mapped[datetime] = mapped_column(default=_now)
    expires_at: Mapped[datetime]
    ended_at: Mapped[datetime | None]
    ended_by: Mapped[str | None] = mapped_column(String(254))


class SecurityDigest(Base):
    """When the weekly "fix these five" message goes out. ``next_run_at`` is also the claim, as
    for scheduled scans. Whether it goes out at all is the notification rule ``security.digest``."""

    __tablename__ = "security_digests"

    org_id: Mapped[str] = mapped_column(String(64), primary_key=True, default=DEFAULT_ORG)
    weekday: Mapped[int] = mapped_column(Integer, default=0)  # 0 is Monday
    hour: Mapped[int] = mapped_column(Integer, default=8)  # in ``timezone``
    timezone: Mapped[str] = mapped_column(String(64), default="UTC")
    next_run_at: Mapped[datetime | None]
    last_sent_at: Mapped[datetime | None]
    updated_by: Mapped[str] = mapped_column(String(254))
    updated_at: Mapped[datetime] = mapped_column(default=_now)


class Runbook(Base):
    """A team's own steps for a kind of problem (ADR 0058). ``match_kind`` says what
    ``match_value`` is: the kind of problem the rules name (``problem``, as in
    "CrashLoopBackOff"), or an alert label (``label``, as in "alertname=HighLatency")."""

    __tablename__ = "runbooks"
    __table_args__ = (Index("ix_runbooks_match", "org_id", "match_kind", "match_value"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    org_id: Mapped[str] = mapped_column(String(64), default=DEFAULT_ORG)
    title: Mapped[str] = mapped_column(String(120))
    match_kind: Mapped[str] = mapped_column(String(16))  # problem|label
    match_value: Mapped[str] = mapped_column(String(320))  # lower case for a problem
    body: Mapped[str] = mapped_column(Text)  # Markdown, bounded (runbooks/models.py)
    updated_by: Mapped[str] = mapped_column(String(254))
    created_at: Mapped[datetime] = mapped_column(default=_now)
    updated_at: Mapped[datetime] = mapped_column(default=_now)


class ChatThread(Base):
    """A thread the bot started in a chat tool, and the investigation it is about: a question in
    the thread is answered from that investigation (ADR 0047)."""

    __tablename__ = "chat_threads"
    __table_args__ = (
        UniqueConstraint("org_id", "platform", "channel_id", "thread_id", name="uq_chat_threads"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    org_id: Mapped[str] = mapped_column(String(64), default=DEFAULT_ORG)
    platform: Mapped[str] = mapped_column(String(16))  # slack, teams
    channel_id: Mapped[str] = mapped_column(String(64))
    thread_id: Mapped[str] = mapped_column(String(64))
    investigation_id: Mapped[str] = mapped_column(String(36))
    project_id: Mapped[str] = mapped_column(String(36))  # what the channel could see then
    focus: Mapped[str | None] = mapped_column(String(255))  # the workload asked about, if one
    created_at: Mapped[datetime] = mapped_column(default=_now)


class ChatIdentity(Base):
    """Which KubeiQ user a chat account is, once that user tied the two with a one-time code.
    Needed before anything is approved from chat."""

    __tablename__ = "chat_identities"
    __table_args__ = (
        UniqueConstraint("org_id", "platform", "team_id", "user_id", name="uq_chat_identities"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    org_id: Mapped[str] = mapped_column(String(64), default=DEFAULT_ORG)
    platform: Mapped[str] = mapped_column(String(16))
    team_id: Mapped[str] = mapped_column(String(64))
    user_id: Mapped[str] = mapped_column(String(64))
    username: Mapped[str] = mapped_column(String(254))
    # The user's id, not only the name: someone created later under the same name is not them.
    kubeiq_user_id: Mapped[str | None] = mapped_column(String(36))
    name: Mapped[str | None] = mapped_column(String(80))  # as the chat tool calls them
    created_at: Mapped[datetime] = mapped_column(default=_now)


class ChatLinkCode(Base):
    """A one-time code that ties a chat account to the signed-in user who asked for it. Only its
    hash is kept, and in the database, so that any replica can take it."""

    __tablename__ = "chat_link_codes"

    code_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    org_id: Mapped[str] = mapped_column(String(64), default=DEFAULT_ORG)
    kubeiq_user_id: Mapped[str] = mapped_column(String(36))
    username: Mapped[str] = mapped_column(String(254))
    expires_at: Mapped[datetime]


class ChatEvent(Base):
    """Something the bot was asked to do, kept two days: the limits per channel and per person
    are counted from these rows, so they hold across replicas and restarts."""

    __tablename__ = "chat_events"
    __table_args__ = (Index("ix_chat_events_counted", "org_id", "kind", "key", "created_at"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    org_id: Mapped[str] = mapped_column(String(64), default=DEFAULT_ORG)
    kind: Mapped[str] = mapped_column(String(16))  # scan, question, link
    key: Mapped[str] = mapped_column(String(160))  # the channel, or the chat account
    created_at: Mapped[datetime] = mapped_column(default=_now)
