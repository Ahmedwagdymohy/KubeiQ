"""Hosted mode (ADR 0085): nothing reaches into the network KubeiQ Cloud runs in."""

import asyncio
import ipaddress
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from kubeiq.clusters import registry as registry_module
from kubeiq.clusters.errors import describe_error
from kubeiq.clusters.uploaded import UploadedKubeconfigSource
from kubeiq.core import addresses, config, hosted
from kubeiq.core.config import Settings
from kubeiq.db import session as db_session
from kubeiq.db.models import LogSource, McpSource, McpSourceTool
from kubeiq.git import http as git_http
from kubeiq.git.models import GitError
from kubeiq.logsources import http as logs_http
from kubeiq.logsources import service as logs
from kubeiq.logsources.models import DEFAULT_FIELDS, HistoryQuery
from kubeiq.main import create_app
from kubeiq.mcp_sources import agent as outside
from kubeiq.mcp_sources import client as mcp_client
from kubeiq.notifications import channels
from kubeiq.notifications.models import Alert
from kubeiq.settings import crypto
from kubeiq.tunnel import hub as hub_module
from tests.conftest import AUTH
from tests.database import database_url
from tests.test_settings import KUBECONFIG

PUBLIC, PRIVATE = "93.184.216.34", "10.0.0.7"
# Where each name leads. Nothing here is looked up for real.
NAMES = {
    "public.example.com": PUBLIC,
    "inside.example.com": PRIVATE,
    "both.example.com": f"{PUBLIC},{PRIVATE}",
    "metadata.example.com": "169.254.169.254",
    "loop.example.com": "127.0.0.1",
    "shared.example.com": "100.64.0.9",  # carrier-grade NAT: some clouds put pods there
}
TOKEN = {"name": "edge", "token": "sa-token"}
ADMIN = {"username": "owner@example.com", "role": "admin"}


def _resolve(url: str) -> list[addresses.IPAddress]:
    from urllib.parse import urlsplit

    host = urlsplit(url).hostname or ""
    if host in NAMES:
        return [ipaddress.ip_address(a) for a in NAMES[host].split(",")]
    try:
        return [ipaddress.ip_address(host)]
    except ValueError:
        raise OSError("no such name") from None


@pytest.fixture
def hosted_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setenv("KUBEIQ_HOSTED", "true")
    monkeypatch.setenv("KUBEIQ_SECRET_KEY", "a-test-encryption-key")
    monkeypatch.setenv("KUBEIQ_DATABASE_URL", database_url(tmp_path / "test.db"))
    monkeypatch.setenv("KUBEIQ_DATA_DIR", str(tmp_path))
    # What a careless deployment could leave behind; hosted mode must not act on any of it.
    monkeypatch.setenv("KUBEIQ_ALLOW_PRIVATE_WEBHOOKS", "true")
    monkeypatch.setenv("KUBEIQ_ALLOW_PRIVATE_SOURCES", "true")
    monkeypatch.setenv("KUBEIQ_KUBECONFIG", str(tmp_path / "kubeconfig"))
    (tmp_path / "kubeconfig").write_text(KUBECONFIG)
    monkeypatch.setattr(addresses, "resolve", _resolve)
    caches = (
        config.get_settings,
        db_session.get_engine,
        db_session.get_sessionmaker,
        registry_module.get_registry,
        registry_module.get_local_source,
        registry_module.get_uploaded_source,
        registry_module.get_token_source,
        registry_module.get_agent_source,
        hub_module.get_hub,
        crypto._fernet,
    )
    for fn in caches:
        fn.cache_clear()
    yield
    for fn in caches:
        fn.cache_clear()


@pytest.fixture
def cloud(hosted_env: None) -> Iterator[TestClient]:
    with TestClient(create_app(), headers=AUTH) as client:
        yield client


# ---------- Starting ----------


@pytest.mark.parametrize("missing", ["secret_key", "master_key"])
def test_hosted_mode_does_not_start_without_its_keys(missing: str) -> None:
    keys: dict[str, Any] = {"secret_key": "s" * 32, "master_key": "kiq-m", missing: None}
    with pytest.raises(ValidationError, match=f"KUBEIQ_{missing.upper()}"):
        Settings(_env_file=None, hosted=True, **keys)
    with pytest.raises(ValidationError, match="KUBEIQ_"):
        Settings(_env_file=None, hosted=True, **{**keys, missing: "  "})


def test_hosted_mode_switches_off_what_reaches_inward(hosted_env: None) -> None:
    settings = config.get_settings()
    assert settings.hosted
    assert settings.allow_private_webhooks is False
    assert settings.kubeconfig is None and settings.kubeconfig_localhost_alias is None
    assert settings.cors_origins == []


def test_a_self_hosted_install_is_not_changed() -> None:
    settings = Settings(_env_file=None, allow_private_webhooks=True, kubeconfig="/x")
    assert not settings.hosted and settings.allow_private_webhooks and settings.kubeconfig == "/x"
    hosted.check_public("https://10.0.0.7:6443")  # no error: private addresses are theirs


# ---------- Clusters ----------


def test_only_the_agent_tokens_and_the_connect_command_bring_clusters(cloud: TestClient) -> None:
    methods = {type(s).__name__ for s in registry_module.get_registry()._sources}
    assert methods == {"UploadedKubeconfigSource", "TokenSource", "AgentSource"}
    # The server's own kubeconfig has a cluster in it, and it is not listed.
    assert cloud.get("/api/v1/clusters", params={"all": True, "check": False}).json() == []


@pytest.mark.parametrize(
    ("method", "path", "body"),
    [
        ("post", "/api/v1/settings/kubeconfigs", {"name": "staging", "content": KUBECONFIG}),
        ("get", "/api/v1/settings/gke", None),
        ("put", "/api/v1/settings/gke", {"projects": []}),
        ("post", "/api/v1/settings/gke/check", {"project_id": "p"}),
        ("get", "/api/v1/settings/eks", None),
        ("put", "/api/v1/settings/eks", {"scopes": []}),
        ("get", "/api/v1/settings/aks", None),
        ("put", "/api/v1/settings/aks", {"scopes": []}),
    ],
)
def test_this_machines_files_and_identity_are_closed(
    cloud: TestClient, method: str, path: str, body: dict[str, Any] | None
) -> None:
    response = cloud.request(method, path, json=body)
    assert response.status_code == 403, response.text
    assert "KubeiQ Cloud" in response.json()["detail"]


@pytest.mark.parametrize(
    "server",
    [
        f"https://{PRIVATE}:6443",
        "https://inside.example.com",
        "https://both.example.com",  # one private answer is enough to refuse
        "https://metadata.example.com",
        "https://loop.example.com:6443",
        "https://shared.example.com",
        "https://[::ffff:10.0.0.7]",
        "https://nowhere.example.com",
    ],
)
def test_a_token_cluster_must_be_on_the_public_internet(cloud: TestClient, server: str) -> None:
    for path in ("/api/v1/settings/token-clusters/test", "/api/v1/settings/token-clusters"):
        response = cloud.post(path, json={**TOKEN, "server": server})
        if path.endswith("/test"):
            assert response.status_code == 200
            error = response.json()["error"]
        else:
            assert response.status_code == 422
            error = response.json()["detail"]
        assert "public internet" in error or "could not be found" in error
        assert "Agent" in error
    assert cloud.get("/api/v1/clusters", params={"all": True, "check": False}).json() == []


def test_a_public_api_server_is_tried(cloud: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    from kubeiq.api.v1 import settings as settings_api
    from kubeiq.clusters.base import ClusterStatus

    seen: list[str] = []

    async def reached(client: Any, *_: Any, **__: Any) -> ClusterStatus:
        seen.append(client.configuration.host)
        return ClusterStatus(reachable=True, can_read=True, version="v1.33.0")

    monkeypatch.setattr(settings_api, "test_client", reached)
    added = cloud.post(
        "/api/v1/settings/token-clusters", json={**TOKEN, "server": "https://public.example.com"}
    )
    assert added.status_code == 201, added.text
    assert seen == ["https://public.example.com"]


def test_a_stored_address_is_checked_again_when_it_is_used(hosted_env: None) -> None:
    """A cluster saved before, or a name that now leads inside, never gets a client."""
    source = UploadedKubeconfigSource()
    import yaml

    private = yaml.safe_load(KUBECONFIG)  # its server is https://10.0.0.1:6443
    with pytest.raises(hosted.NotPublicAddressError) as refused:
        source.client_for(private, "staging")
    assert "Agent" in describe_error(refused.value)
    private["clusters"][0]["cluster"]["server"] = "https://public.example.com"
    private["clusters"][0]["cluster"]["proxy-url"] = "http://10.0.0.9:3128"
    client = source.client_for(private, "staging")
    assert client.configuration.host == "https://public.example.com"
    assert client.configuration.proxy is None  # a proxy would carry the call inside


# ---------- AI, notifications ----------


@pytest.mark.parametrize(
    ("base", "ok"),
    [
        ("https://public.example.com/v1", True),
        ("http://127.0.0.1:11434", False),
        ("https://127.0.0.1:11434", False),
        ("http://inside.example.com:4000", False),
        ("https://inside.example.com:4000", False),
        ("https://both.example.com", False),
        ("http://postgres:5432", False),
        ("http://public.example.com/v1", False),  # public, but in the open
    ],
)
def test_an_ai_endpoint_must_be_on_the_public_internet(
    cloud: TestClient, base: str, ok: bool
) -> None:
    body = {"name": "Gateway", "provider": "custom", "model": "m", "api_base": base, "api_key": "k"}
    response = cloud.post("/api/v1/settings/ai/connections", json=body)
    assert response.status_code == (201 if ok else 422), response.text
    if not ok:
        said = ("public internet", "Could not find", "must start with https://")
        assert any(text in response.text for text in said)


def test_a_provider_that_signs_in_as_the_server_is_not_offered(cloud: TestClient) -> None:
    offered = [p["id"] for p in cloud.get("/api/v1/settings/providers").json()]
    assert "bedrock" not in offered and "openai" in offered
    body = {"name": "Ours", "provider": "bedrock", "model": "anthropic.claude"}
    response = cloud.post("/api/v1/settings/ai/connections", json=body)
    assert response.status_code == 422 and "KubeiQ Cloud" in response.text


@pytest.mark.parametrize(
    "url",
    [
        "https://inside.example.com/hook",
        "https://shared.example.com/hook",  # 100.64.x is not "private", and is not public
        "https://both.example.com/hook",
        "https://198.18.0.1/hook",
        "http://public.example.com/hook",  # no certificate says who answered
        "http://public.example.com:8080/hook",
    ],
)
def test_webhooks_stay_public_whatever_the_environment_says(hosted_env: None, url: str) -> None:
    with pytest.raises(channels.SendError, match="public internet"):
        channels.check_address(url)
    assert channels.check_address("https://public.example.com/hook")


def test_a_webhook_is_sent_to_the_address_that_was_checked(
    hosted_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Not to wherever the name leads a moment later, and never after a redirect."""
    from kubeiq.core import public_https

    sent: list[tuple[str, str]] = []
    answers = iter([200, 302])

    def post(url: str, address: Any, headers: Any, body: bytes, *, deadline: float) -> int:
        sent.append((url, str(address)))
        return next(answers)

    def never(*_: Any, **__: Any) -> None:
        raise AssertionError("the name was looked up again to connect")

    monkeypatch.setattr(public_https, "post", post)
    monkeypatch.setattr(channels._opener, "open", never)
    alert = Alert(
        key="k", rule="workload.failing", cluster_id=None, cluster=None, title="t", text="b"
    )
    hook = {"url": "https://public.example.com/hook"}
    channels.send("slack", hook, alert)
    assert sent == [("https://public.example.com/hook", PUBLIC)]
    with pytest.raises(channels.SendError, match="redirects"):
        channels.send("slack", hook, alert)


def test_a_connection_without_a_key_never_borrows_the_servers(
    hosted_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """LiteLLM falls back to OPENAI_API_KEY and its like when no key is passed."""
    from pydantic import SecretStr

    from kubeiq.agent import llm
    from kubeiq.agent.connection import Connection

    monkeypatch.setenv("OPENAI_API_KEY", "sk-ours")
    bare = Connection(id="c", name="c", model="openai/gpt-4.1")
    assert llm._key(bare) == "none"
    assert llm._key(Connection(id="c", name="c", model="openai/gpt-4.1", saved=False)) == "none"
    own = Connection(id="c", name="c", model="openai/gpt-4.1", api_key=SecretStr("sk-theirs"))
    assert llm._key(own) == "sk-theirs"
    config.get_settings.cache_clear()
    monkeypatch.setenv("KUBEIQ_HOSTED", "false")
    assert llm._key(bare) is None  # self-hosted: the server's key is the admin's own


def test_mail_goes_to_public_servers_only(
    hosted_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    dialled: list[str] = []

    class Refuse:
        def __init__(self, host: str, *_: Any, **__: Any) -> None:
            dialled.append(host)
            raise OSError("stop here")

    monkeypatch.setattr(channels.smtplib, "SMTP", Refuse)
    alert = Alert(
        key="k", rule="workload.failing", cluster_id=None, cluster=None, title="t", text="b"
    )
    mail = {"sender": "a@example.com", "to": "b@example.com", "port": 25}
    with pytest.raises(channels.SendError, match="public internet"):
        channels.send("email", {**mail, "host": "inside.example.com"}, alert)
    with pytest.raises(channels.SendError, match="public internet"):
        channels.send("email", {**mail, "host": PRIVATE}, alert)
    assert dialled == []
    with pytest.raises(channels.SendError, match="Email failed"):
        channels.send("email", {**mail, "host": "public.example.com"}, alert)
    assert dialled == ["public.example.com"]


# ---------- The customer's side ----------


def test_the_app_is_told_it_is_hosted(cloud: TestClient) -> None:
    assert cloud.get("/api/v1/auth/me").json()["hosted"] is True
    assert cloud.get("/api/v1/auth/providers").json()["hosted"] is True
    about = cloud.get("/api/v1/settings/about").json()
    assert about["local_kubeconfig"] == {"path": "", "contexts": 0, "error": None}
    assert cloud.get("/api/v1/plan").json()["accepts_keys"] is False


def test_sessions_are_always_marked_secure(cloud: TestClient) -> None:
    created = cloud.post("/api/v1/users", json=ADMIN).json()
    with TestClient(cloud.app) as browser:  # plain http, as the API sees it behind the proxy
        login = browser.post(
            "/api/v1/auth/login",
            json={"username": ADMIN["username"], "password": created["password"]},
        )
        assert login.status_code == 200, login.text
        assert "secure" in login.headers["set-cookie"].lower()


def test_a_reset_keeps_the_admin_who_asked_for_it(cloud: TestClient) -> None:
    """The customer has no master key to come back with."""
    owner = cloud.post("/api/v1/users", json=ADMIN).json()
    cloud.post("/api/v1/users", json={"username": "second@example.com", "role": "user"})
    with TestClient(cloud.app, base_url="https://testserver") as browser:
        browser.post(
            "/api/v1/auth/login",
            json={"username": ADMIN["username"], "password": owner["password"]},
        )
        done = browser.post("/api/v1/settings/danger/reset", json={"confirm": "reset workspace"})
        assert done.status_code == 204, done.text
        assert browser.get("/api/v1/auth/me").status_code == 200  # still signed in
    names = {u["username"] for u in cloud.get("/api/v1/users").json()["users"]}
    assert ADMIN["username"] in names and "second@example.com" not in names


# ---------- Company sign-in: OpenID Connect is core since ADR 0039 ----------


def _oidc(issuer: str) -> dict[str, Any]:
    return {
        "settings": {
            "enabled": True,
            "address": "https://acme.cloud.example.com",
            "issuer": issuer,
            "client_id": "kubeiq",
            "client_secret": "s3cret",
        }
    }


@pytest.mark.parametrize(
    "issuer",
    [
        "https://inside.example.com",
        "https://both.example.com/realms/x",
        "https://metadata.example.com",
        "https://shared.example.com",
        f"https://{PRIVATE}:8443",
        "http://localhost:8080",  # "this machine" is ours on KubeiQ Cloud
        "http://127.0.0.1:8080",
    ],
)
def test_an_openid_connect_issuer_must_be_on_the_public_internet(
    cloud: TestClient, monkeypatch: pytest.MonkeyPatch, issuer: str
) -> None:
    from kubeiq.auth.oidc import outbound

    def never(*_: Any, **__: Any) -> None:
        raise AssertionError("a connection was opened")

    monkeypatch.setattr(outbound.socket, "create_connection", never)
    monkeypatch.setattr(outbound.urllib.request.HTTPSHandler, "https_open", never)
    tried = cloud.post("/api/v1/settings/oidc/test", json=_oidc(issuer)).json()
    assert tried["ok"] is False, tried
    assert any(
        said in tried["message"]
        for said in ("public internet", "without https", "not an address an identity provider")
    )


def test_openid_connect_calls_go_to_the_address_that_was_checked(
    cloud: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Discovery, keys and the token endpoint: never a second look-up of the name."""
    from kubeiq.auth.oidc import outbound

    dialled: list[tuple[str, int]] = []

    def connect(address: tuple[str, int], *_: Any, **__: Any) -> None:
        dialled.append(address)
        raise OSError("stop here")

    monkeypatch.setattr(outbound.socket, "create_connection", connect)
    tried = cloud.post(
        "/api/v1/settings/oidc/test", json=_oidc("https://public.example.com/realms/x")
    ).json()
    assert tried["ok"] is False and "Could not reach public.example.com" in tried["message"]
    assert dialled == [(PUBLIC, 443)]


def test_endpoints_a_public_provider_names_must_be_public_too(
    hosted_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A discovery document is the provider's word: its token endpoint and keys are checked."""
    from kubeiq.auth.oauth import SignInError
    from kubeiq.auth.oidc import outbound, protocol
    from kubeiq.auth.oidc.config import Oidc, parse

    issuer = "https://public.example.com"
    document = {
        "issuer": issuer,
        "authorization_endpoint": f"{issuer}/auth",
        "token_endpoint": "https://inside.example.com/token",
        "jwks_uri": f"{issuer}/keys",
    }
    monkeypatch.setattr(outbound, "get_json", lambda *_, **__: document)
    provider = parse(Oidc, _oidc(issuer)["settings"])
    with pytest.raises(SignInError, match="public internet"):
        protocol._discover(provider, ("k", "k"))
    document["token_endpoint"] = f"{issuer}/token"
    document["jwks_uri"] = "http://public.example.com/keys"
    with pytest.raises(SignInError, match="without https"):
        protocol._discover(provider, ("k", "k"))


# ---------- Second round of the review ----------


async def test_an_ai_endpoint_must_be_encrypted(hosted_env: None) -> None:
    from kubeiq.agent import llm

    with pytest.raises(llm.LLMError, match="must start with https://"):
        await llm.check_endpoint("http://public.example.com/v1")
    await llm.check_endpoint("https://public.example.com/v1")


async def test_a_scanner_download_is_checked_at_every_hop(
    hosted_env: None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The release host redirects to where the file is: each hop is public HTTPS, or it ends."""
    from email.message import Message

    from kubeiq.core import public_https
    from kubeiq.products.security import tools

    asked: list[str] = []

    def answer(status: int, location: str = "") -> public_https.Answer:
        headers = Message()
        if location:
            headers["Location"] = location
        return public_https.Answer(status, headers, b"archive" if status == 200 else b"")

    hops = {
        "https://public.example.com/a.tar.gz": answer(302, "/b.tar.gz"),
        "https://public.example.com/b.tar.gz": answer(302, "https://inside.example.com/c"),
    }
    real = public_https._checked

    def get(url: str, headers: dict[str, str], **_: Any) -> public_https.Answer:
        asked.append(url)
        real(url)  # the real check of the address
        return hops[url]

    monkeypatch.setattr(public_https, "get", get)
    with pytest.raises(tools.ToolError, match="Could not download trivy"):
        tools._download_public("trivy", "https://public.example.com/a.tar.gz")
    assert asked[-1] == "https://inside.example.com/c" and len(asked) == 3
    for bad in ("http://public.example.com/x", "https://public.example.com:8443/x"):
        with pytest.raises(tools.ToolError):
            tools._download_public("trivy", bad)
    hops["https://public.example.com/b.tar.gz"] = answer(200)
    assert tools._download_public("trivy", "https://public.example.com/a.tar.gz") == b"archive"


# ---------- Log stores, outside MCP servers and Git hosts (ADR 0055, ADR 0056, ADR 0051) ----------

LOG_SOURCES = "/api/v1/settings/log-sources"
MCP_SOURCES = "/api/v1/settings/mcp-sources"
NOT_PUBLIC = "is not a public address"
INSIDE = ("https://inside.example.com", f"http://{PRIVATE}:3100", "https://both.example.com")


def test_private_sources_are_closed_whatever_the_environment_says(hosted_env: None) -> None:
    assert config.get_settings().allow_private_sources  # the setting is on, and not asked
    assert not addresses.private_sources_allowed()
    for url in (*INSIDE, "http://loop.example.com:3100", "https://metadata.example.com"):
        with pytest.raises(addresses.AddressError, match=NOT_PUBLIC):
            addresses.check_source_address(url, "A log store")
    found = addresses.check_source_address("https://public.example.com", "A log store")
    assert [str(a) for a in found] == [PUBLIC]


@pytest.mark.parametrize("url", INSIDE)
def test_a_log_store_must_be_on_the_public_internet(cloud: TestClient, url: str) -> None:
    source = {"name": "main", "kind": "loki", "url": url, "clusters": ["token:edge"]}
    saved = cloud.post(LOG_SOURCES, json=source)
    assert saved.status_code == 422, saved.text
    assert NOT_PUBLIC in saved.json()["detail"]
    tested = cloud.post(f"{LOG_SOURCES}/test", json={"source": source})
    assert tested.json()["ok"] is False and NOT_PUBLIC in tested.json()["message"]
    assert cloud.get(LOG_SOURCES).json() == []


def test_a_log_store_saved_earlier_is_not_asked(hosted_env: None) -> None:
    row = LogSource(
        name="main",
        kind="loki",
        url="https://inside.example.com",
        auth="none",
        clusters=["token:edge"],
        fields=DEFAULT_FIELDS["loki"].model_dump(),
        created_by="admin",
    )
    now = datetime.now(UTC)
    query = HistoryQuery(namespace="shop", pod="web-1", start=now - timedelta(hours=1), end=now)
    with pytest.raises(logs_http.SourceError, match=NOT_PUBLIC):
        logs.read(row, query, "token:edge")
    tested = asyncio.run(logs.test(row))
    assert tested.ok is False and NOT_PUBLIC in tested.message


METRICS = "/api/v1/metrics"
EDGE = {"cluster_id": "token:edge"}


def _edge(cloud: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    from kubeiq.api.v1 import settings as settings_api
    from kubeiq.clusters.base import ClusterStatus

    async def reached(*_: Any, **__: Any) -> ClusterStatus:
        return ClusterStatus(reachable=True, can_read=True, version="v1.33.0")

    monkeypatch.setattr(settings_api, "test_client", reached)
    added = cloud.post(
        "/api/v1/settings/token-clusters", json={**TOKEN, "server": "https://public.example.com"}
    )
    assert added.status_code == 201, added.text


@pytest.mark.parametrize(
    "url", [*INSIDE, "http://loop.example.com:9090", "https://metadata.example.com"]
)
def test_a_metrics_address_must_be_on_the_public_internet(
    cloud: TestClient, monkeypatch: pytest.MonkeyPatch, url: str
) -> None:
    """ADR 0042 with hosted mode: refused when saved, when tried, and when used, whatever
    KUBEIQ_ALLOW_PRIVATE_SOURCES says (``hosted_env`` sets it to true)."""
    from kubeiq.metrics.client import PromSource, UrlTransport
    from kubeiq.metrics.models import MetricsConfig, MetricsError

    _edge(cloud, monkeypatch)
    source = {"config": {"mode": "url", "url": url}}
    saved = cloud.put(f"{METRICS}/source", params=EDGE, json=source)
    assert saved.status_code == 422, saved.text
    assert NOT_PUBLIC in saved.json()["detail"]
    assert cloud.get(f"{METRICS}/source", params=EDGE).json() is None
    tested = cloud.post(f"{METRICS}/source/test", params=EDGE, json=source).json()
    assert tested["ok"] is False and "not an address" in tested["detail"]

    def never(request: httpx.Request) -> httpx.Response:
        raise AssertionError("no request may be made")

    saved_earlier = UrlTransport(
        MetricsConfig(mode="url", url=url), None, httpx.MockTransport(never)
    )
    with pytest.raises(MetricsError, match="not an address"):
        asyncio.run(PromSource(saved_earlier).instant("up"))


def test_a_public_metrics_address_is_saved(
    cloud: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _edge(cloud, monkeypatch)
    source = {"config": {"mode": "url", "url": "https://public.example.com"}}
    assert cloud.put(f"{METRICS}/source", params=EDGE, json=source).status_code == 200
    assert addresses.may_call("https://public.example.com") == [ipaddress.ip_address(PUBLIC)]


@pytest.mark.parametrize("url", [f"{address}/mcp" for address in INSIDE])
def test_an_mcp_server_must_be_on_the_public_internet(cloud: TestClient, url: str) -> None:
    saved = cloud.post(MCP_SOURCES, json={"name": "Monitoring", "url": url})
    assert saved.status_code == 422, saved.text
    assert NOT_PUBLIC in saved.json()["detail"]
    assert cloud.get(MCP_SOURCES).json() == []
    with pytest.raises(mcp_client.SourceError, match=NOT_PUBLIC):
        asyncio.run(mcp_client.check_address(url))


def test_an_mcp_server_saved_earlier_is_not_called(cloud: TestClient) -> None:
    async def saved_earlier() -> str:
        async with db_session.get_sessionmaker()() as session:
            row = McpSource(name="Monitoring", url="https://inside.example.com/mcp")
            session.add(row)
            await session.flush()
            session.add(
                McpSourceTool(
                    source_id=row.id,
                    name="alerts",
                    schema='{"type": "object"}',
                    read_only=True,
                    seen="1",
                    pin="1",
                    allowed=True,
                )
            )
            await session.commit()
            source_id = row.id
        await db_session.get_engine().dispose()  # its connections belong to this loop
        return source_id

    async def ask() -> str:
        async with db_session.get_sessionmaker()() as session:
            tools = await outside.load(session, "investigation 1", None)
        await db_session.get_engine().dispose()
        assert tools is not None
        return await tools.run("ext_monitoring_alerts", {})

    source_id = asyncio.run(saved_earlier())
    again = cloud.post(f"{MCP_SOURCES}/{source_id}/refresh")  # the test of a saved server
    assert again.status_code == 502 and NOT_PUBLIC in again.json()["detail"]
    answer = asyncio.run(ask())
    assert answer.startswith("error: Monitoring could not be asked.") and NOT_PUBLIC in answer


def test_a_git_host_must_be_on_the_public_internet(hosted_env: None) -> None:
    for url in ("https://inside.example.com/api/v4", "https://both.example.com/api/v3"):
        with pytest.raises(GitError, match="public address"):
            git_http.checked_address(url)
    assert str(git_http.checked_address("https://public.example.com/api/v4")) == PUBLIC
