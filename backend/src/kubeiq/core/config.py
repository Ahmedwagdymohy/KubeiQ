"""Application settings loaded from environment variables (prefix ``KUBEIQ_``)."""

import json
from functools import lru_cache
from typing import Annotated, Literal, Self

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

from kubeiq.core.products import IDS, ProductId, parse


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="KUBEIQ_", env_file=".env", extra="ignore")

    env: Literal["development", "production", "test"] = "development"
    log_level: str = "INFO"
    log_json: bool = False
    # Only needed when the app and the API are on different origins (local development).
    # A JSON list or a comma-separated string: http://localhost:3000,http://localhost:3002
    cors_origins: Annotated[list[str], NoDecode] = ["http://localhost:3000"]

    # The products this KubeiQ runs, comma-separated (ADR 0037). Empty: all of them.
    products: Annotated[list[ProductId], NoDecode] = list(IDS)

    # SQLite by default (zero setup). Postgres: postgresql+asyncpg://user:pass@host/kubeiq
    database_url: str = "sqlite+aiosqlite:///./kubeiq.db"
    # Off: every query opens its own connection. Only for tests, where several event loops
    # share one engine (Postgres connections belong to the loop that opened them).
    database_pool: bool = True
    max_concurrent_investigations: int = 4

    # Where KubeiQ keeps local state such as the generated encryption key (/data in Docker).
    data_dir: str = "."
    # Encrypts API keys and uploaded kubeconfigs at rest. Generated into data_dir when unset.
    secret_key: SecretStr | None = None

    # A Pro or Enterprise license key (ADR 0020). One saved in Settings wins over this.
    license_key: SecretStr | None = None

    # Admin sign-in (like LiteLLM): username "admin" + master key. Generated when unset.
    master_key: SecretStr | None = None
    admin_username: str = "admin"
    session_days: int = 7
    # Answers to a company sign-in that fail, or that make KubeiQ call the identity provider,
    # from one client address in a minute. Anyone can send them. 0: no limit.
    sso_answers_per_minute: int = Field(default=60, ge=0)
    # Where the browser app lives when it is not on the API's origin (local development:
    # http://localhost:3000). Sign-in with Google returns there. Empty: the API's own origin.
    app_url: str | None = None

    # How often to record each cluster's usage for trend lines (ADR 0015). 0 turns it off.
    usage_sample_seconds: int = 60
    # How often the alert engine checks clusters for notifications. 0 turns it off.
    alert_seconds: int = 60
    # Watch: scheduled scans that keep incidents. False stops the loop whatever Settings say
    # (tests, or a replica that should not scan).
    watch: bool = True
    # Automatic fixes (ADR 0070). False forbids them whatever Settings say: the kill switch an
    # operator has without signing in.
    autofix: bool = True
    # What Changed (ADR 0019): days Watch keeps its journal of spec changes. 0 keeps none.
    change_journal_days: int = 14
    # Notification webhooks may point into private networks (10.x, 192.168.x, ...). Off by
    # default; loopback and cloud metadata addresses are refused either way.
    allow_private_webhooks: bool = False
    # Sources an admin adds (log sources, MCP sources, a metrics address) may be on this machine
    # or inside the network around KubeiQ: that is where an in-cluster Loki, a private MCP server
    # or a self-hosted Prometheus lives. False: only addresses on the public internet are called,
    # and a test never repeats what the target answered. Hosted mode never allows them, whatever
    # this says (core/addresses.py). Cloud metadata addresses are refused either way.
    allow_private_sources: bool = True
    # Upgrade Advisor: show the bundled support calendars and prices of EKS, GKE and AKS. Off
    # until someone has read them against the providers' pages; the page links there instead.
    upgrade_provider_dates: bool = False
    # On the cluster KubeiQ itself runs in, let YAML applied through KubeiQ ask for access to a
    # node (hostPath, hostPID, privileged, ...). Off: such a pod could read KubeiQ's keys from the
    # node (clusters/home.py). No effect on other clusters, or outside a cluster.
    allow_host_pods_on_home_cluster: bool = False
    # The chat bot (ADR 0047): scans and thread questions one channel may ask for, on top of a
    # few a minute. A scan is real work on the cluster, and a question may cost AI tokens.
    chat_scans_per_hour: int = 12
    chat_scans_per_day: int = 60
    chat_questions_per_hour: int = 60
    chat_questions_per_day: int = 300

    # Ask public registries for existing tags when an image's tag does not exist (ADR 0030). The
    # switch in Settings overrides this once an admin has used it.
    registry_lookup: bool = False

    # OAuth on the MCP endpoint (ADR 0054): AI tools register themselves and a signed-in person
    # agrees. Off unless an admin turns it on: personal API tokens are then the only way in, and
    # tokens given while it was on stop working.
    mcp_oauth: bool = False

    # Headlamp's desktop app sends the origin "null" (ADR 0059). True answers it for the four
    # reads its plugin makes with an API token, never with a cookie. Off by default.
    headlamp_desktop: bool = False

    # Cluster Security scanners (ADR 0016). Unset: KubeiQ installs pinned, verified versions into
    # <data_dir>/scanners on first use. Set to use binaries you provide (air-gapped installs).
    trivy_path: str | None = None
    kubescape_path: str | None = None
    # Cosign, for verifying image signatures (ADR 0072). Installed on first use, like the scanners.
    cosign_path: str | None = None
    # KubeLinter, for the manifest check beside Trivy. Only used when it is set here.
    kube_linter_path: str | None = None
    security_scan_minutes: int = 20  # a scan that takes longer is stopped
    # Starts the scans admins scheduled. False stops it whatever Settings say, like ``watch``.
    security_schedule: bool = True
    # Cluster Cost (ADR 0060): how often every cluster is read for usage history and daily cost.
    # 0 turns the sampling off; the pages still price a cluster when someone opens them.
    cost_sample_seconds: int = 300
    # Where an admin installed kube-bench (deploy/kube-bench.yaml).
    node_checks_namespace: str = "kubeiq-node-checks"

    # The KubeiQ Agent image the served install manifest uses (ADR 0017). Empty: the published
    # image from the same build as this backend, ghcr.io/ahmedwagdymohy/kubeiq-agent:<image_tag>.
    agent_image: str | None = None
    image_tag: str = "main"  # set in the backend image when it is built

    kubeconfig: str | None = None
    # Set to host.docker.internal when running in Docker against kind/minikube/k3d clusters.
    kubeconfig_localhost_alias: str | None = None

    # What to call the cluster KubeiQ runs in. Set by the Helm chart, which also gives the pod a
    # service account with the read-only role. Unset: that cluster is not listed.
    in_cluster_name: str | None = None

    # LLM via LiteLLM. Model uses LiteLLM naming, e.g. "litellm_proxy/<alias>", "openai/gpt-4.1",
    # "anthropic/<model>", "bedrock/<model>", "azure/<deployment>", "ollama/llama3.1".
    llm_model: str | None = None
    llm_api_base: str | None = None  # LiteLLM proxy URL, Azure endpoint, Ollama host, ...
    llm_api_key: SecretStr | None = (
        None  # optional; provider env vars (OPENAI_API_KEY, ...) also work
    )
    llm_api_version: str | None = None  # Azure OpenAI only
    llm_timeout: float = 60.0
    llm_max_retries: int = 2
    llm_temperature: float = 0.0
    agent_max_steps: int = 6
    agent_max_incidents: int = 3  # cap AI investigations per run to bound cost
    # Model tokens KubeiQ may use per day (UTC), all features together. 0 = no cap.
    llm_daily_tokens: int = 0
    # The same in US dollars. Only calls with a known price can be counted in money, so a call
    # without one runs under this cap only when the token cap above bounds it (ADR 0026).
    llm_daily_cost: float = 0
    # A folder of detector packs: YAML rules, no code (docs/detector-packs.md). Read at start.
    detector_packs_dir: str = ""

    # This KubeiQ runs on our servers for one customer (ADR 0085, ``core/hosted.py``): everything
    # it calls must be on the public internet, and it never uses this machine's kubeconfig or
    # cloud identity. Set by ``deploy/cloud``, never by a customer.
    hosted: bool = False

    @field_validator("admin_username")
    @classmethod
    def _not_the_platform(cls, value: str) -> str:
        # The names the activity log gives to what KubeiQ does by itself (auth/models.py).
        if value.strip().lower() in ("kubeiq", "kubeiq-autofix"):
            raise ValueError(
                f"KUBEIQ_ADMIN_USERNAME cannot be {value!r}: KubeiQ records its own actions "
                "under that name. Choose another name for the admin"
            )
        return value

    @field_validator("products", mode="before")
    @classmethod
    def _parse_products(cls, value: object) -> object:
        return parse(value) if isinstance(value, str) else value or list(IDS)

    @field_validator("cors_origins", mode="before")
    @classmethod
    def _split_origins(cls, value: object) -> object:
        if isinstance(value, str):
            value = value.strip()
            if value.startswith("["):
                return json.loads(value)
            return [origin.strip() for origin in value.split(",") if origin.strip()]
        return value

    @model_validator(mode="after")
    def _hosted(self) -> Self:
        """Hosted mode refuses to start half-configured, and switches off what reaches inward."""
        if not self.hosted:
            return self
        missing = [
            name
            for name, value in (
                ("KUBEIQ_SECRET_KEY", self.secret_key),
                ("KUBEIQ_MASTER_KEY", self.master_key),
            )
            if value is None or not value.get_secret_value().strip()
        ]
        if missing:
            # Keys made up on the volume would be lost with it, and nobody would hold a copy.
            raise ValueError(f"KUBEIQ_HOSTED needs {' and '.join(missing)} to be set")
        self.allow_private_webhooks = False
        self.kubeconfig = None
        self.kubeconfig_localhost_alias = None
        self.cors_origins = []  # the app and the API share one origin
        # The cluster KubeiQ itself runs in (set by the Helm chart) is ours, not the customer's.
        if "in_cluster_name" in type(self).model_fields:
            object.__setattr__(self, "in_cluster_name", None)
        return self

    @field_validator("cors_origins")
    @classmethod
    def _named_origins(cls, value: list[str]) -> list[str]:
        """Every entry is one page's address. ``null`` is what every page without an address of
        its own sends (local files, sandboxed frames), and ``*`` is everyone: with either, any
        such page could call KubeiQ with the signed-in person's cookie."""
        for origin in value:
            if origin.strip().lower() == "null" or "*" in origin:
                raise ValueError(
                    f"KUBEIQ_CORS_ORIGINS cannot hold {origin.strip()!r}: name each address, "
                    "like https://headlamp.example.com"
                )
        return value


@lru_cache
def get_settings() -> Settings:
    return Settings()
