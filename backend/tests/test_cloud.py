"""What EKS and AKS share: how requests leave, how clusters are trusted, the commands, the API."""

import json
import shutil
import ssl
import subprocess
import threading
from collections.abc import Iterator
from datetime import timedelta
from http.server import BaseHTTPRequestHandler, HTTPServer
from ipaddress import ip_address
from pathlib import Path
from typing import Any

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
from fastapi.testclient import TestClient
from kubernetes.client import VersionApi
from kubernetes.client.exceptions import ApiException
from urllib3.exceptions import MaxRetryError

from kubeiq.clusters import cloud, cloud_commands, registry
from kubeiq.clusters.aks import AksSource
from kubeiq.clusters.aws import Aws
from kubeiq.clusters.azure import Azure
from kubeiq.clusters.cloud import Http, MetadataSilentError, bearer_client
from kubeiq.clusters.eks import EksSource
from kubeiq.clusters.errors import CloudError, describe_error
from kubeiq.main import create_app
from kubeiq.memory import service as memory
from tests.fake_clouds import (
    CA,
    PRINCIPAL,
    START,
    SUBSCRIPTION,
    Clock,
    FakeAws,
    FakeAzure,
    aks_cluster,
    eks_cluster,
)
from tests.test_api_tokens import member, sign_in

CONNECT_SH = Path(__file__).resolve().parents[2] / "deploy/connect.sh"


VERSION = {
    **dict.fromkeys(
        "buildDate compiler gitCommit gitTreeState goVersion major minor platform".split(), "x"
    ),
    "gitVersion": "v1.33.1",
}


# How requests leave


class Recorder(BaseHTTPRequestHandler):
    seen: list[tuple[str, dict[str, str]]]
    hang: threading.Event

    def do_GET(self) -> None:
        type(self).seen.append((self.path, {k.lower(): v for k, v in self.headers.items()}))
        if self.path == "/hang":
            type(self).hang.wait(5)
            return
        if self.path == "/redirect":
            self.send_response(302)
            self.send_header("Location", "/elsewhere")
            self.end_headers()
            return
        self.send_response(200)
        self.end_headers()
        self.wfile.write(json.dumps(VERSION).encode())

    def log_message(self, *_: object) -> None: ...


def certificates(folder: Path) -> tuple[bytes, Path]:
    """(CA, server file): a CA and a certificate it signed for localhost."""

    def issue(
        name: str, key: Any, issuer: str, signer: Any, *extra: x509.ExtensionType
    ) -> x509.Certificate:
        builder = (
            x509.CertificateBuilder()
            .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)]))
            .issuer_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, issuer)]))
            .public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(START - timedelta(days=3650))
            .not_valid_after(START + timedelta(days=3650))
        )
        for extension in extra:
            builder = builder.add_extension(extension, critical=False)
        return builder.sign(signer, hashes.SHA256())

    ca_key, key = (ec.generate_private_key(ec.SECP256R1()) for _ in range(2))
    ca_id = x509.SubjectKeyIdentifier.from_public_key(ca_key.public_key())
    usage = x509.KeyUsage(True, False, False, False, False, True, True, False, False)
    ca = issue("ca", ca_key, "ca", ca_key, x509.BasicConstraints(True, None), ca_id, usage)
    names = x509.SubjectAlternativeName(
        [x509.DNSName("localhost"), x509.IPAddress(ip_address("127.0.0.1"))]
    )
    by = x509.AuthorityKeyIdentifier.from_issuer_subject_key_identifier(ca_id)
    leaf = issue("localhost", key, "ca", ca_key, names, by)
    pem = serialization.Encoding.PEM
    file = folder / "server.pem"
    file.write_bytes(
        leaf.public_bytes(pem)
        + key.private_bytes(pem, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    )
    return ca.public_bytes(pem), file


@pytest.fixture
def server(tmp_path: Path) -> Iterator[Any]:
    """Starts the recorder, with TLS when given a certificate file."""
    started: list[HTTPServer] = []

    class Handler(Recorder):
        seen: list[tuple[str, dict[str, str]]] = []  # noqa: RUF012 - one per test
        hang = threading.Event()

    def start(certificate: Path | None = None) -> tuple[str, list[tuple[str, dict[str, str]]]]:
        http = HTTPServer(("127.0.0.1", 0), Handler)
        if certificate:
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            context.load_cert_chain(certificate)
            http.socket = context.wrap_socket(http.socket, server_side=True)
        threading.Thread(target=http.serve_forever, daemon=True).start()
        started.append(http)
        scheme = "https" if certificate else "http"
        return f"{scheme}://localhost:{http.server_port}", Handler.seen

    yield start
    Handler.hang.set()
    for http in started:
        http.shutdown()
        http.server_close()


def test_cloud_apis_are_https_only() -> None:
    with pytest.raises(ValueError, match="HTTPS"):
        Http().api("GET", "http://management.azure.com/", {})


def test_a_token_does_not_follow_a_redirect_or_give_way_to_netrc(
    server: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ca, file = certificates(tmp_path)
    (tmp_path / "ca.pem").write_bytes(ca)
    netrc = tmp_path / "netrc"
    netrc.write_text("machine localhost login someone password else\n")
    monkeypatch.setenv("REQUESTS_CA_BUNDLE", str(tmp_path / "ca.pem"))
    monkeypatch.setenv("NETRC", str(netrc))
    url, seen = server(file)
    reply = Http().api("GET", f"{url}/redirect", {"Authorization": "Bearer mine"})
    assert reply.status == 302
    assert [(p, h["authorization"]) for p, h in seen] == [("/redirect", "Bearer mine")]


def test_a_cloud_api_with_an_unknown_certificate_is_refused(server: Any, tmp_path: Path) -> None:
    url, seen = server(certificates(tmp_path)[1])
    with pytest.raises(CloudError, match="could not reach localhost") as caught:
        Http().api("GET", f"{url}/", {"Authorization": "Bearer mine"})
    assert "mine" not in str(caught.value)
    assert seen == []


def test_metadata_never_goes_through_a_proxy(server: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:9")
    monkeypatch.setenv("http_proxy", "http://127.0.0.1:9")
    monkeypatch.delenv("NO_PROXY", raising=False)
    monkeypatch.delenv("no_proxy", raising=False)
    url, _ = server()
    reply = Http().metadata("GET", f"{url}/", {})
    assert reply is not None
    assert reply.status == 200


def test_metadata_tells_silence_from_absence(server: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cloud, "METADATA_TIMEOUT", 0.2)
    url, _ = server()
    with pytest.raises(MetadataSilentError):
        Http().metadata("GET", f"{url}/hang", {})
    assert Http().metadata("GET", "http://127.0.0.1:9/", {}) is None


def test_replies_do_not_show_their_body() -> None:
    assert "secret" not in repr(cloud.Reply(200, b"secret"))


# How clusters are trusted


def test_a_client_trusts_the_clusters_ca_only_and_sends_the_token(
    server: Any, tmp_path: Path
) -> None:
    ca, file = certificates(tmp_path)
    url, seen = server(file)
    client = bearer_client(url, ca, tmp_path, lambda: "short-lived")
    assert VersionApi(client).get_code(_request_timeout=5).git_version == "v1.33.1"
    assert seen[0][1]["authorization"] == "Bearer short-lived"

    seen.clear()
    stranger = bearer_client(url, CA, tmp_path, lambda: "short-lived")
    with pytest.raises(MaxRetryError):
        VersionApi(stranger).get_code(_request_timeout=5)
    assert seen == []  # the token never left


def test_a_failing_token_is_explained_where_the_cluster_is_shown(tmp_path: Path) -> None:
    def fail() -> str:
        raise CloudError("This VM has no managed identity")

    client = bearer_client("https://localhost:9", CA, tmp_path, fail)
    with pytest.raises(CloudError) as caught:
        VersionApi(client).get_code(_request_timeout=1)
    assert describe_error(caught.value) == "This VM has no managed identity"


# Commands


NASTY = ["a b", "$(touch x)", "`id`", "it's", 'say "hi"', "a;b", "<not-a placeholder>", "*"]


@pytest.mark.parametrize("value", NASTY)
def test_every_value_reaches_the_program_as_one_word(value: str, tmp_path: Path) -> None:
    line = cloud_commands.command("printf", "%s|", value, "end")
    shell = shutil.which("sh") or "/bin/sh"
    done = subprocess.run(  # noqa: S603
        [shell, "-c", line], capture_output=True, text=True, check=True, cwd=tmp_path
    )
    assert done.stdout == f"{value}|end|"
    assert list(tmp_path.iterdir()) == []


def test_placeholders_stay_readable() -> None:
    assert cloud_commands.command("aws", "--region", "<region>") == "aws --region <region>"


@pytest.mark.parametrize(
    ("args", "binding", "subject"),
    [
        (["--user", PRINCIPAL], "kubeiq-readonly-user", f"--user {PRINCIPAL}"),
        (["--group", "kubeiq"], "kubeiq-readonly-group", "--group kubeiq"),
        (["--google-identity", "a@b"], "kubeiq-readonly-google", "--user a@b"),
    ],
)
def test_connect_script_binds_the_role_without_creating_a_token(
    tmp_path: Path, args: list[str], binding: str, subject: str
) -> None:
    log = tmp_path / "log"
    kubectl = tmp_path / "kubectl"
    kubectl.write_text(f'#!/bin/sh\necho "$@" >>"{log}"\n[ "$2" != get-contexts ] || echo test\n')
    kubectl.chmod(0o755)
    done = subprocess.run(  # noqa: S603
        ["/bin/sh", str(CONNECT_SH), "--context", "test", *args],
        capture_output=True,
        text=True,
        env={"PATH": f"{tmp_path}:/usr/bin:/bin"},
    )
    assert done.returncode == 0, done.stderr
    calls = log.read_text()
    assert f"create clusterrolebinding {binding} --clusterrole kubeiq-readonly {subject}" in calls
    assert "secret" not in calls
    assert "kubeiq-changes" not in calls


# The settings API


class Clouds:
    def __init__(self) -> None:
        clock = Clock()
        self.aws, self.azure = FakeAws(clock), FakeAzure(clock)
        self.eks = EksSource(Aws(self.aws, {}, clock))
        self.aks = AksSource(Azure(self.azure, {}, clock))


@pytest.fixture
def clouds(monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest) -> Clouds:
    """Fakes in place of the registry's own sources, before the app of ``client`` starts."""
    fakes = Clouds()
    registry.get_eks_source.cache_clear()
    registry.get_aks_source.cache_clear()
    monkeypatch.setattr(registry, "EksSource", lambda: fakes.eks)
    monkeypatch.setattr(registry, "AksSource", lambda: fakes.aks)
    request.addfinalizer(registry.get_eks_source.cache_clear)
    request.addfinalizer(registry.get_aks_source.cache_clear)
    return fakes


@pytest.fixture
def app(clouds: Clouds, client: TestClient) -> TestClient:
    return client


EKS_BODY = {"scopes": [{"region": "us-east-1"}]}
AKS_BODY = {"scopes": [{"subscription_id": SUBSCRIPTION}]}


def activity(client: TestClient) -> list[tuple[str, str | None]]:
    return [(e["action"], e["detail"]) for e in client.get("/api/v1/audit").json()]


def test_saves_regions_lists_clusters_and_records_it(clouds: Clouds, app: TestClient) -> None:
    app.post("/api/v1/projects", json={"name": "Shop", "scopes": [], "members": []})
    clouds.aws.clusters = {"us-east-1": [eks_cluster("shop"), eks_cluster("new", endpoint=None)]}
    saved = app.put("/api/v1/settings/eks", json=EKS_BODY)
    assert saved.status_code == 200, saved.text
    body = saved.json()
    assert body["identity"]["role_arn"] == "arn:aws:iam::111122223333:role/kubeiq"
    assert body["scopes"] == [
        {
            "region": "us-east-1",
            "role_arn": None,
            "clusters": 1,
            "error": None,
            "skipped": [{"name": "new", "location": "us-east-1", "reason": "It has no API yet"}],
        }
    ]
    assert app.get("/api/v1/settings/eks").json() == body
    listed = app.get("/api/v1/clusters?check=false").json()
    assert [c["id"] for c in listed] == ["eks:111122223333/us-east-1/shop"]
    assert ("settings.eks", "us-east-1") in activity(app)
    for secret in ("very-secret", "session-", "ASIA"):
        assert secret not in saved.text


def test_saves_subscriptions_and_records_it(clouds: Clouds, app: TestClient) -> None:
    clouds.azure.clusters = [aks_cluster("shop"), aks_cluster("old", aadProfile=None)]
    body = app.put("/api/v1/settings/aks", json=AKS_BODY).json()
    assert body["scopes"][0]["clusters"] == 1
    assert "Microsoft Entra ID" in body["scopes"][0]["skipped"][0]["reason"]
    assert ("settings.aks", SUBSCRIPTION) in activity(app)
    assert "eyJ" not in json.dumps(body)


def test_what_was_saved_is_there_after_a_restart(clouds: Clouds, app: TestClient) -> None:
    app.put("/api/v1/settings/eks", json=EKS_BODY)
    app.put("/api/v1/settings/aks", json=AKS_BODY)
    clouds.eks.set_scopes([])
    clouds.aks.set_scopes([])
    with TestClient(create_app()):
        assert [s.region for s in clouds.eks.scopes] == ["us-east-1"]
        assert [s.subscription_id for s in clouds.aks.scopes] == [SUBSCRIPTION]


def test_removing_all_clusters_forgets_the_clouds(clouds: Clouds, app: TestClient) -> None:
    clouds.aws.clusters = {"us-east-1": [eks_cluster("shop")]}
    app.put("/api/v1/settings/eks", json=EKS_BODY)
    app.put("/api/v1/settings/aks", json=AKS_BODY)
    done = app.post("/api/v1/settings/danger/remove-clusters", json={"confirm": "remove clusters"})
    assert done.status_code == 204
    assert clouds.eks.list_clusters() == []
    assert app.get("/api/v1/settings/eks").json()["scopes"] == []
    assert app.get("/api/v1/settings/aks").json()["scopes"] == []


def test_team_memory_forgets_the_clusters_of_a_removed_region_only(
    clouds: Clouds, app: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    forgotten: set[str] = set()

    async def forget(_: Any, ids: Any) -> None:
        forgotten.update(ids)

    monkeypatch.setattr(memory, "forget_clusters", forget)
    clouds.aws.clusters = {"us-east-1": [eks_cluster("shop")], "eu-west-1": [eks_cluster("web")]}
    both = [{"region": "us-east-1"}, {"region": "eu-west-1"}]
    app.put("/api/v1/settings/eks", json={"scopes": both})
    clouds.aws.clusters["us-east-1"] = []  # AWS does not list it now, the region stays
    app.put("/api/v1/settings/eks", json={"scopes": both})
    assert forgotten == set()
    app.put("/api/v1/settings/eks", json=EKS_BODY)
    assert forgotten == {"eks:111122223333/eu-west-1/web"}


class Answer:
    """The Kubernetes API of a cluster: /version answers or fails, then namespaces do."""

    version: Exception | None = None
    namespaces: Exception | None = None

    def __init__(self, _client: object) -> None: ...

    def get_code(self, **_: object) -> Any:
        if Answer.version:
            raise Answer.version
        return type("Info", (), {"git_version": "v1.33.1"})

    def list_namespace(self, **_: object) -> Any:
        if Answer.namespaces:
            raise Answer.namespaces
        return type("List", (), {"items": []})


@pytest.fixture
def answer(monkeypatch: pytest.MonkeyPatch) -> type[Answer]:
    monkeypatch.setattr(registry, "VersionApi", Answer)
    monkeypatch.setattr(registry, "CoreV1Api", Answer)
    monkeypatch.setattr(Answer, "version", None)
    monkeypatch.setattr(Answer, "namespaces", None)
    return Answer


def test_check_gives_each_cluster_its_state_and_commands(
    clouds: Clouds, app: TestClient, answer: type[Answer]
) -> None:
    clouds.aws.clusters = {"us-east-1": [eks_cluster("shop")]}
    check = {"region": "us-east-1"}
    ready = app.post("/api/v1/settings/eks/check", json=check).json()
    assert ready["clusters"][0] == {
        "name": "shop",
        "location": "us-east-1",
        "reachable": True,
        "version": "v1.33.1",
        "can_read": True,
        "error": None,
        "commands": [],
    }
    answer.version = ApiException(status=401)  # what EKS says without an access entry
    refused = app.post("/api/v1/settings/eks/check", json=check).json()["clusters"][0]
    assert (refused["reachable"], refused["can_read"]) == (True, False)
    assert "access entry" in refused["error"]
    assert refused["commands"][0].startswith("aws eks create-access-entry")
    assert app.get("/api/v1/settings/eks").json()["scopes"] == []  # nothing saved


def test_check_of_a_subscription_uses_this_kubeiqs_script(
    clouds: Clouds, app: TestClient, answer: type[Answer]
) -> None:
    answer.namespaces = ApiException(status=403)
    kubernetes_rbac = {"managed": True, "enableAzureRBAC": False}
    clouds.azure.clusters = [
        aks_cluster("shop", aadProfile=kubernetes_rbac),
        aks_cluster("old", aadProfile=None),
    ]
    body = {"subscription_id": SUBSCRIPTION}
    old, shop = app.post(
        "/api/v1/settings/aks/check", json=body, headers={"host": "kubeiq.example"}
    ).json()["clusters"]
    assert "http://kubeiq.example/api/v1/connect.sh" in shop["commands"][-1]
    assert old["commands"] == []
    assert "Microsoft Entra ID" in old["error"]

    clouds.azure.denied = {"list"}
    denied = app.post("/api/v1/settings/aks/check", json=body).json()
    assert denied["clusters"] == []
    assert denied["commands"][0].startswith("az role definition create")


def test_a_refused_cluster_says_what_is_missing_everywhere(
    clouds: Clouds, app: TestClient, answer: type[Answer]
) -> None:
    clouds.aws.clusters = {"us-east-1": [eks_cluster("shop")]}
    app.put("/api/v1/settings/eks", json=EKS_BODY)
    answer.namespaces = ApiException(status=403)
    status = app.get("/api/v1/clusters/eks:111122223333/us-east-1/shop").json()["status"]
    assert status["can_read"] is False
    assert "access entry" in status["error"]


@pytest.mark.parametrize("cloud_id", ["eks", "aks"])
def test_only_admins(cloud_id: str, clouds: Clouds, app: TestClient) -> None:
    member(app, "dana", [])
    path = f"/api/v1/settings/{cloud_id}"
    scope = (EKS_BODY if cloud_id == "eks" else AKS_BODY)["scopes"][0]
    for who, expected in ((TestClient(app.app), 401), (sign_in(app, "dana", "dana-password"), 403)):
        assert who.get(path).status_code == expected
        assert who.put(path, json={"scopes": [scope]}).status_code == expected
        assert who.post(f"{path}/check", json=scope).status_code == expected
    assert clouds.aws.meta == clouds.azure.meta == []


@pytest.mark.parametrize(
    ("path", "scope"),
    [
        ("eks", {"region": "us-east-1.evil.example/"}),
        ("eks", {"region": "us-east-1", "role_arn": "x"}),
        ("aks", {"subscription_id": "../x"}),
    ],
)
def test_hostile_input_stops_before_any_request(
    path: str, scope: dict[str, str], clouds: Clouds, app: TestClient
) -> None:
    assert app.post(f"/api/v1/settings/{path}/check", json=scope).status_code == 422
    assert app.put(f"/api/v1/settings/{path}", json={"scopes": [scope]}).status_code == 422
    assert clouds.aws.calls == clouds.azure.calls == []
