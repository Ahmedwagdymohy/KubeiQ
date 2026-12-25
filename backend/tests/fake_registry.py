"""An image registry on this machine, over real TLS, that stands in for any host name.

``install`` sends every connection KubeiQ would make to a public address here instead, and keeps
what was asked. Nothing leaves the machine: a name that is not in ``addresses`` does not resolve.
"""

import ipaddress
import json
import socket
import ssl
import threading
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from kubeiq.core import addresses, public_https

PUBLIC = "93.184.215.14"
NAMES = [
    "registry.example.test",
    "auth.example.test",
    "mirror.example.test",
    "registry-1.docker.io",
    "auth.docker.io",
]


def _certificate(folder: Path) -> Path:
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "KubeiQ tests")])
    now = datetime.now(UTC)
    certificate = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=1))
        .not_valid_after(now + timedelta(days=1))
        .add_extension(x509.SubjectAlternativeName([x509.DNSName(n) for n in NAMES]), False)
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), True)
        .sign(key, hashes.SHA256())
    )
    path = folder / "registry.pem"
    path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
        + certificate.public_bytes(serialization.Encoding.PEM)
    )
    return path


Route = Callable[["Request"], None]


class Request(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    registry: "FakeRegistry"

    def log_message(self, *args: Any) -> None:
        pass

    def do_GET(self) -> None:
        self.host = self.headers["Host"].split(":")[0]
        parts = urlsplit(self.path)
        self.query = {k: v[0] for k, v in parse_qs(parts.query).items()}
        self.registry.asked.append((self.host, self.path, dict(self.headers)))
        route = self.registry.routes.get((self.host, parts.path))
        if route is None:
            self.answer(404, {"errors": [{"code": "NAME_UNKNOWN"}]})
        else:
            route(self)

    def answer(self, status: int, body: Any, headers: dict[str, str] | None = None) -> None:
        raw = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(status)
        for name, value in (headers or {}).items():
            self.send_header(name, value)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        try:
            self.wfile.write(raw)
        except OSError:
            pass  # KubeiQ hung up, as it should on a huge answer

    def drip(self, seconds: float) -> None:
        """Headers, then a byte now and then: a socket timeout alone never ends this."""
        self.send_response(200)
        self.send_header("Content-Length", "100000")
        self.end_headers()
        end = time.monotonic() + seconds
        try:
            while time.monotonic() < end:
                self.wfile.write(b" ")
                self.wfile.flush()
                time.sleep(0.05)
        except OSError:
            pass


class FakeRegistry:
    def __init__(self, folder: Path) -> None:
        self.routes: dict[tuple[str, str], Route] = {}
        self.asked: list[tuple[str, str, dict[str, str]]] = []
        self.connected: list[str] = []  # the addresses KubeiQ chose to connect to
        self.addresses = {name: [PUBLIC] for name in NAMES}
        self.pem = _certificate(folder)
        handler = type("Handler", (Request,), {"registry": self})
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(self.pem)
        self.server.socket = context.wrap_socket(self.server.socket, server_side=True)
        threading.Thread(target=self.server.serve_forever, args=(0.02,), daemon=True).start()

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()

    def install(self, monkeypatch: pytest.MonkeyPatch) -> None:
        real = ssl.create_default_context

        def resolve(url: str) -> list[addresses.IPAddress]:
            found = self.addresses.get(urlsplit(url).hostname or "")
            if not found:
                raise OSError("name not known")
            return [ipaddress.ip_address(a) for a in found]

        def connect(address: str, port: int, timeout: float) -> socket.socket:
            assert port == 443
            self.connected.append(address)
            return socket.create_connection(self.server.server_address[:2], timeout)

        monkeypatch.setattr(addresses, "resolve", resolve)
        monkeypatch.setattr(public_https, "_connect", connect)
        monkeypatch.setattr(
            public_https.ssl, "create_default_context", lambda: real(cafile=str(self.pem))
        )

    def list(
        self,
        tags: list[str],
        path: str = "library/nginx",
        host: str = "registry-1.docker.io",
        token: str | None = "anonymous-token",  # noqa: S107 - not a credential
        realm: str = "https://auth.docker.io/token",
        page: int = 1000,
    ) -> None:
        """A repository with these tags, behind an anonymous token unless ``token`` is None."""
        where = f"/v2/{path}/tags/list"

        def answer(request: Request) -> None:
            if token and request.headers.get("Authorization") != f"Bearer {token}":
                challenge = (
                    f'Bearer realm="{realm}",service="registry",scope="repository:{path}:pull"'
                )
                request.answer(401, {"errors": []}, {"WWW-Authenticate": challenge})
                return
            start = tags.index(request.query["last"]) + 1 if "last" in request.query else 0
            part = tags[start : start + page]
            more = {}
            if start + page < len(tags):
                more["Link"] = f'<{where}?last={part[-1]}&n={page}>; rel="next"'
            request.answer(200, {"name": path, "tags": part}, more)

        self.routes[(host, where)] = answer
        if token:
            at = urlsplit(realm)
            self.routes[(at.hostname or "", at.path)] = lambda r: r.answer(200, {"token": token})
