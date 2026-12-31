"""Settings API models. Secrets are write-only: responses only say whether one is saved."""

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field, SecretStr

from kubeiq.clusters.aks import AksIdentity, AksScope, AksScopeStatus
from kubeiq.clusters.eks import EksIdentity, EksScope, EksScopeStatus
from kubeiq.clusters.gke import GkeIdentity, GkeProject, GkeProjectStatus


class ConnectionIn(BaseModel):
    """One AI model connection. Unknown fields are refused, never ignored."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=60, pattern=r"\S")
    provider: str = Field(max_length=32)
    model: str = Field(min_length=1, max_length=200, pattern=r"\S")
    api_base: str | None = Field(default=None, max_length=500)
    api_version: str | None = Field(default=None, max_length=64)
    # None keeps the saved key, "" removes it, any other value replaces it.
    api_key: SecretStr | None = Field(default=None, max_length=8192)


class ConnectionTestIn(ConnectionIn):
    id: str | None = None  # the saved connection these values are an edit of


class ConnectionOut(BaseModel):
    id: str  # "environment" for the model set on the server, which is not edited here
    name: str
    provider: str | None  # None for the environment's
    model: str
    litellm_model: str
    api_base: str | None
    api_version: str | None
    api_key_set: bool
    api_key_hint: str | None  # last 4 characters
    price_known: bool  # whether its calls can be counted in money
    problem: str | None = None


class AISettingsIn(BaseModel):
    """Which connection does what, and the limits."""

    model_config = ConfigDict(extra="forbid")

    enabled: bool = True
    default_id: str | None = None
    investigation_id: str | None = None  # None: the default
    simple_id: str | None = None  # log analysis, security summary, alert sentences
    fallback: bool = False  # ask the default when the chosen one fails
    max_incidents: int = Field(default=3, ge=0, le=20)
    max_steps: int = Field(default=6, ge=1, le=20)
    # Per day (UTC) across everything that calls a model, Watch included. 0 = no cap.
    daily_tokens: int = Field(default=0, ge=0, le=1_000_000_000)
    daily_cost: float = Field(default=0, ge=0, le=1_000_000, allow_inf_nan=False)


class AISettingsOut(BaseModel):
    enabled: bool
    connections: list[ConnectionOut]
    default_id: str | None
    investigation_id: str | None
    simple_id: str | None
    fallback: bool
    max_incidents: int
    max_steps: int
    daily_tokens: int
    daily_cost: float
    tokens_today: int = 0
    cost_today: float = 0  # US dollars, of the tokens whose price is known
    unpriced_today: int = 0  # tokens whose price is not known
    active_model: str | None  # what investigates now, None when AI is off
    simple_model: str | None


class TestResult(BaseModel):
    ok: bool
    model: str | None = None
    message: str
    latency_ms: int | None = None


class KubeconfigIn(BaseModel):
    name: str = Field(min_length=1, max_length=40, pattern=r"^[a-z0-9]([a-z0-9-]*[a-z0-9])?$")
    content: str = Field(min_length=10, max_length=256_000)
    project_id: str | None = None  # where its clusters go; the only project when not given


class KubeconfigOut(BaseModel):
    id: str
    name: str
    contexts: list[str]
    warnings: list[str] = Field(default_factory=list)
    created_at: datetime


class GkeSettingsIn(BaseModel):
    projects: list[GkeProject] = Field(max_length=50)


class GkeSettingsOut(BaseModel):
    identity: GkeIdentity
    projects: list[GkeProjectStatus]


class EksSettingsIn(BaseModel):
    scopes: list[EksScope] = Field(max_length=50)


class EksSettingsOut(BaseModel):
    identity: EksIdentity
    scopes: list[EksScopeStatus]


class AksSettingsIn(BaseModel):
    scopes: list[AksScope] = Field(max_length=50)


class AksSettingsOut(BaseModel):
    identity: AksIdentity
    scopes: list[AksScopeStatus]


class GoogleSettingsIn(BaseModel):
    enabled: bool = False
    client_id: str = Field(default="", max_length=255)
    client_secret: str | None = None  # None keeps the saved secret, "" removes it


class GoogleSettingsOut(BaseModel):
    enabled: bool
    client_id: str
    client_secret_set: bool
    client_secret_hint: str | None  # last 4 characters
    redirect_uri: str  # add this in the Google Cloud console


class LocalKubeconfig(BaseModel):
    path: str
    contexts: int
    error: str | None = None


class HeldOut(BaseModel):
    """Something KubeiQ changed in a cluster and means to change back."""

    product: str
    cluster_id: str
    what: str
    restore: list[str] = []  # the commands that do it by hand


class ChangesSettings(BaseModel):
    enabled: bool
    # Sent with "off": turn it off even though KubeiQ could not give everything back.
    force: bool = False
    # Answered: what KubeiQ holds now. Turning changes off gives it back first.
    held: list[HeldOut] = []


class RegistrySettings(BaseModel):
    enabled: bool


class SharingSettings(BaseModel):
    enabled: bool


class AboutOut(BaseModel):
    version: str
    database: str
    secrets: str
    local_kubeconfig: LocalKubeconfig
    build: str | None = None
    started_at: datetime | None = None
    python: str | None = None
    clusters: int = 0
    users: int = 0


class WorkspaceSettings(BaseModel):
    """Display preferences for everyone in the workspace (Settings, General)."""

    show_usage: bool = True  # usage bars from metrics-server
    namespace_badges: bool = True  # the Namespace column in all-namespace lists
    compact_rows: bool = False  # the default; each user can change it under Appearance
    confirm_delete: bool = True  # type the name to delete; always on for production clusters


class DangerIn(BaseModel):
    confirm: str = Field(max_length=64)
