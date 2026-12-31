"""KubeiQ Cloud and a cluster API server that somebody else controls (clusters/public_only.py).

A real TLS server on this machine plays the customer's "cluster". Its name leads to a public
address in the test's own name table, and connections to that address land on the test server.
"""

import base64
import datetime
import http.server
import ipaddress
import socket
import ssl
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import yaml
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
from kubernetes.client import CoreV1Api
from kubernetes.client.exceptions import ApiException
from kubernetes.stream import stream
from urllib3.exceptions import HTTPError

from kubeiq.clusters import public_only
from kubeiq.clusters.errors import describe_error
from kubeiq.clusters.uploaded import UploadedKubeconfigSource
from kubeiq.core import hosted
from tests import test_hosted
from tests.test_hosted import PRIVATE, PUBLIC

NAME = "public.example.com"
pytest_plugins: list[str] = []
hosted_env = test_hosted.hosted_env


def _certificate() -> tuple[bytes, bytes]:
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, NAME)])
    now = datetime.datetime.now(datetime.UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(minutes=5))
        .not_valid_after(now + datetime.timedelta(hours=1))
        .add_extension(x509.SubjectAlternativeName([x509.DNSName(NAME)]), critical=False)
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .sign(key, hashes.SHA256())
    )
    return (
        cert.public_bytes(serialization.Encoding.PEM),
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        ),
    )


class Cluster:
    """What the test server saw and how it answers."""

    def __init__(self) -> None:
        self.paths: list[str] = []
        self.redirect_to: str | None = None
        self.port = 0
        self.ca = b""

    def kubeconfig(self, **cluster: Any) -> dict[str, Any]:
        spec = {
            "server": f"https://{NAME}:{self.port}",
            "certificate-authority-data": base64.b64encode(self.ca).decode(),
            **cluster,
        }
        return {
            "apiVersion": "v1",
            "kind": "Config",
            "current-context": "c",
            "clusters": [{"name": "c", "cluster": spec}],
            "contexts": [{"name": "c", "context": {"cluster": "c", "user": "u"}}],
            "users": [{"name": "u", "user": {"token": "sa-token"}}],
        }


@pytest.fixture
def cluster(hosted_env: None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Cluster]:
    state = Cluster()

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            state.paths.append(self.path)
            if state.redirect_to:
                self.send_response(302)
                self.send_header("Location", state.redirect_to)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            body = b'{"kind":"NamespaceList","apiVersion":"v1","items":[]}'
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args: Any) -> None:
            pass

    state.ca, key = _certificate()
    (tmp_path / "tls.crt").write_bytes(state.ca)
    (tmp_path / "tls.key").write_bytes(key)
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    tls.load_cert_chain(tmp_path / "tls.crt", tmp_path / "tls.key")
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)  # HTTP/1.0: no keep-alive
    server.socket = tls.wrap_socket(server.socket, server_side=True)
    state.port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()

    real = socket.create_connection
    dialled: list[str] = []

    def connect(address: tuple[str, int], *args: Any, **kwargs: Any) -> socket.socket:
        dialled.append(address[0])
        assert address[0] == PUBLIC, f"connected to {address[0]}, which nobody checked"
        return real(("127.0.0.1", address[1]), *args, **kwargs)

    monkeypatch.setattr(public_only.socket, "create_connection", connect)
    state.dialled = dialled  # type: ignore[attr-defined]
    yield state
    server.shutdown()
    server.server_close()


def _client(cluster: Cluster, **spec: Any) -> Any:
    return UploadedKubeconfigSource().client_for(cluster.kubeconfig(**spec), "c")


def test_a_public_cluster_with_a_good_certificate_works(cluster: Cluster) -> None:
    listed = CoreV1Api(_client(cluster)).list_namespace(_request_timeout=10)
    assert listed.items == [] and cluster.paths == ["/api/v1/namespaces"]


@pytest.mark.parametrize(
    "location",
    [
        "http://169.254.169.254/latest/meta-data/",
        f"https://{PRIVATE}/api/v1/namespaces",
        "https://inside.example.com/api/v1/namespaces",
        "https://public.example.com/elsewhere",
    ],
)
def test_a_redirect_is_an_answer_and_is_never_followed(cluster: Cluster, location: str) -> None:
    cluster.redirect_to = location
    with pytest.raises(ApiException) as answered:
        CoreV1Api(_client(cluster)).list_namespace(_request_timeout=10)
    assert answered.value.status == 302
    assert cluster.paths == ["/api/v1/namespaces"]  # one request, and nothing went elsewhere
    assert set(cluster.dialled) == {PUBLIC}  # type: ignore[attr-defined]


def test_a_name_that_leads_inside_later_is_refused_at_the_next_connection(
    cluster: Cluster, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The client is cached for hours; the name is looked up again for every connection."""
    api = CoreV1Api(_client(cluster))
    api.list_namespace(_request_timeout=10)
    monkeypatch.setitem(test_hosted.NAMES, NAME, PRIVATE)
    with pytest.raises(HTTPError) as refused:
        api.list_namespace(_request_timeout=10)
    assert "Agent" in describe_error(refused.value)
    assert "not on the public internet" in describe_error(refused.value)
    assert len(cluster.paths) == 1
    monkeypatch.setitem(test_hosted.NAMES, NAME, f"{PUBLIC},{PRIVATE}")  # one of two is enough
    with pytest.raises(HTTPError):
        api.list_namespace(_request_timeout=10)
    assert len(cluster.paths) == 1


@pytest.mark.parametrize(
    ("spec", "says"),
    [
        ({"server": f"http://{NAME}:8080/x"}, "https://"),
        ({"insecure-skip-tls-verify": True}, "insecure-skip-tls-verify"),
        ({"tls-server-name": "kubernetes.default"}, "tls-server-name"),
        ({"server": f"https://user:pw@{NAME}"}, "user name"),
    ],
)
def test_what_a_kubeconfig_may_not_ask_for(
    cluster: Cluster, spec: dict[str, Any], says: str
) -> None:
    kubeconfig = cluster.kubeconfig(**spec)
    if "insecure-skip-tls-verify" in spec:
        del kubeconfig["clusters"][0]["cluster"]["certificate-authority-data"]
    with pytest.raises(hosted.NotPublicAddressError) as refused:
        UploadedKubeconfigSource().client_for(yaml.safe_load(yaml.safe_dump(kubeconfig)), "c")
    assert says in str(refused.value)
    assert cluster.paths == []


def test_nothing_but_https_leaves_the_client(cluster: Cluster) -> None:
    """The scanners' proxy and log streams use the client's pool directly."""
    pool = _client(cluster).rest_client.pool_manager
    assert isinstance(pool, public_only.PublicOnlyPoolManager)
    with pytest.raises(HTTPError):
        pool.request("GET", f"http://{NAME}:{cluster.port}/api")
    cluster.redirect_to = "https://inside.example.com/"
    answer = pool.request("GET", f"https://{NAME}:{cluster.port}/api", redirect=True)
    assert answer.status == 302 and cluster.paths == ["/api"]


def test_a_certificate_for_another_name_is_refused(
    cluster: Cluster, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(test_hosted.NAMES, "other.example.com", PUBLIC)
    kubeconfig = cluster.kubeconfig(server=f"https://other.example.com:{cluster.port}")
    with pytest.raises(HTTPError):
        CoreV1Api(UploadedKubeconfigSource().client_for(kubeconfig, "c")).list_namespace(
            _request_timeout=10
        )
    assert cluster.paths == []


def _exec(api: Any) -> Any:
    return stream(
        CoreV1Api(api).connect_get_namespaced_pod_exec,
        "pod",
        "default",
        command=["sh"],
        stdin=True,
        stdout=True,
        stderr=True,
        tty=True,
        _preload_content=False,
    )


def test_a_terminal_session_does_not_follow_a_redirect(cluster: Cluster) -> None:
    """exec, file transfer and port-forward open a WebSocket: the library would follow three."""
    cluster.redirect_to = "wss://inside.example.com/api/v1/namespaces/default/pods/pod/exec"
    with pytest.raises(ApiException):
        _exec(_client(cluster))
    assert len(cluster.paths) == 1 and set(cluster.dialled) == {PUBLIC}  # type: ignore[attr-defined]


def test_a_terminal_session_checks_the_address_each_time(
    cluster: Cluster, monkeypatch: pytest.MonkeyPatch
) -> None:
    api = _client(cluster)
    monkeypatch.setitem(test_hosted.NAMES, NAME, "169.254.169.254")
    with pytest.raises(ApiException) as refused:
        _exec(api)
    assert "not on the public internet" in str(refused.value)
    assert cluster.paths == []


def test_a_self_hosted_cluster_keeps_the_ordinary_client(monkeypatch: pytest.MonkeyPatch) -> None:
    kubeconfig = Cluster().kubeconfig(server="https://10.0.0.1:6443")
    kubeconfig["clusters"][0]["cluster"]["certificate-authority-data"] = "Zm9v"
    client = UploadedKubeconfigSource().client_for(kubeconfig, "c")
    assert not isinstance(client.rest_client.pool_manager, public_only.PublicOnlyPoolManager)
    assert not getattr(client.configuration, "public_only", False)


def test_addresses_that_are_never_public() -> None:
    from kubeiq.core import public_https

    for never in (
        "168.63.129.16",
        "192.0.0.8",
        "198.18.0.1",
        "192.88.99.1",
        "fec0::1",
        "100.64.1.1",
    ):
        assert not public_https.is_public(ipaddress.ip_address(never)), never
    assert public_https.is_public(ipaddress.ip_address(PUBLIC))
