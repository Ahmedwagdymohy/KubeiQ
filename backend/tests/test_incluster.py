"""The cluster KubeiQ runs in, and moving a generated encryption key into an env value."""

import datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from kubernetes.config import incluster_config

from kubeiq.clusters.base import ClusterNotFoundError, ConnectionMethod
from kubeiq.clusters.incluster import InClusterSource
from kubeiq.core import config
from kubeiq.db.migrate import alembic_config
from kubeiq.settings import crypto


@pytest.fixture
def pod(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """What Kubernetes gives a pod: the API server's address, a token and the cluster's CA."""
    (tmp_path / "token").write_text("first-token")
    (tmp_path / "ca.crt").write_text("-----BEGIN CERTIFICATE-----")
    monkeypatch.setattr(incluster_config, "SERVICE_TOKEN_FILENAME", str(tmp_path / "token"))
    monkeypatch.setattr(incluster_config, "SERVICE_CERT_FILENAME", str(tmp_path / "ca.crt"))
    monkeypatch.setenv("KUBERNETES_SERVICE_HOST", "10.96.0.1")
    monkeypatch.setenv("KUBERNETES_SERVICE_PORT", "443")
    return tmp_path


def test_off_unless_the_chart_names_the_cluster(pod: Path) -> None:
    source = InClusterSource(None)
    assert source.list_clusters() == []
    with pytest.raises(ClusterNotFoundError):
        source.api_client("in-cluster:self")


def test_renaming_the_cluster_keeps_its_id() -> None:
    first, second = (InClusterSource(name).list_clusters()[0] for name in ("prod", "production"))
    assert (first.name, second.name) == ("prod", "production")
    assert first.id == second.id == "in-cluster:self"
    assert first.method is ConnectionMethod.IN_CLUSTER


def test_client_follows_the_renewed_token(pod: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # The verified TLS context is built from the CA file, which is not a real one here.
    monkeypatch.setattr("kubeiq.clusters.incluster.ApiClient", _Client)
    source = InClusterSource("prod")
    client = source.api_client("in-cluster:self")
    configuration = client.configuration
    assert configuration.host == "https://10.96.0.1:443"
    assert configuration.verify_ssl
    assert configuration.auth_settings()["BearerToken"]["value"] == "bearer first-token"

    (pod / "token").write_text("renewed-token")
    later = datetime.datetime.now() + datetime.timedelta(minutes=2)

    class Later(datetime.datetime):
        @classmethod
        def now(cls, tz: datetime.tzinfo | None = None) -> datetime.datetime:  # type: ignore[override]
            return later

    monkeypatch.setattr(incluster_config.datetime, "datetime", Later)
    assert configuration.auth_settings()["BearerToken"]["value"] == "bearer renewed-token"
    assert source.api_client("in-cluster:self") is client
    with pytest.raises(ClusterNotFoundError):
        source.api_client("in-cluster:other")


class _Client:
    def __init__(self, configuration: object) -> None:
        self.configuration = configuration


def test_admins_see_it_as_available_until_a_project_holds_it(
    monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest
) -> None:
    monkeypatch.setenv("KUBEIQ_IN_CLUSTER_NAME", "in-cluster")
    config.get_settings.cache_clear()
    client: TestClient = request.getfixturevalue("client")

    every = client.get("/api/v1/clusters", params={"all": True, "check": False}).json()
    assert [(c["id"], c["name"], c["method"]) for c in every] == [
        ("in-cluster:self", "in-cluster", "in-cluster")
    ]
    assert client.get("/api/v1/clusters", params={"check": False}).json() == []

    project = client.post(
        "/api/v1/projects",
        json={"name": "Default", "scopes": [{"cluster_id": "in-cluster:self", "namespaces": []}]},
    )
    assert project.status_code < 300, project.text
    listed = client.get("/api/v1/clusters", params={"check": False}).json()
    assert [c["id"] for c in listed] == ["in-cluster:self"]


def test_both_keys_exist_after_the_first_start(client: TestClient, tmp_path: Path) -> None:
    """So the first backup holds them. Neither is ever written again."""
    key = tmp_path / crypto.KEY_FILE
    assert key.stat().st_mode & 0o077 == 0
    before = key.read_bytes()
    crypto._fernet.cache_clear()
    crypto.prepare()
    assert key.read_bytes() == before


def test_a_database_url_may_hold_a_percent_sign() -> None:
    url = "postgresql+asyncpg://kubeiq@/kubeiq?host=%2Fvar%2Frun%2Fpostgresql"
    assert alembic_config(url).get_main_option("sqlalchemy.url") == url


def test_a_generated_key_can_move_into_an_env_value(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fresh() -> None:
        for fn in (config.get_settings, crypto._fernet, crypto._fingerprint_key):
            fn.cache_clear()

    monkeypatch.delenv("KUBEIQ_SECRET_KEY", raising=False)
    monkeypatch.setenv("KUBEIQ_DATA_DIR", str(tmp_path))
    fresh()
    saved, print_before = crypto.encrypt("an API key"), crypto.fingerprint("value")
    key_file = tmp_path / crypto.KEY_FILE
    key = key_file.read_text()
    key_file.unlink()

    # Without the prefix it is a passphrase like any other, which makes another key.
    monkeypatch.setenv("KUBEIQ_SECRET_KEY", key)
    fresh()
    with pytest.raises(crypto.SecretError):
        crypto.decrypt(saved)

    monkeypatch.setenv("KUBEIQ_SECRET_KEY", f"fernet:{key}\n")
    fresh()
    assert crypto.decrypt(saved) == "an API key"
    assert crypto.fingerprint("value") == print_before
    assert not key_file.exists()
    fresh()
