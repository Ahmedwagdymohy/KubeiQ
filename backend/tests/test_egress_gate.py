"""The scanners' only way out on KubeiQ Cloud (core/egress_gate.py)."""

import asyncio
import socket
import socketserver
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from kubernetes.client import ApiClient, Configuration

from kubeiq.core import egress_gate
from kubeiq.core.egress_gate import EgressGate
from kubeiq.products.security import runner, tools
from tests import test_hosted
from tests.test_hosted import PUBLIC

hosted_env = test_hosted.hosted_env


class _Echo(socketserver.BaseRequestHandler):
    def handle(self) -> None:
        while data := self.request.recv(1024):
            self.request.sendall(b"registry says: " + data)


@pytest.fixture
def registry(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[str]]:
    """A "public registry" on this machine: connections to the public address land on it."""
    server = socketserver.ThreadingTCPServer(("127.0.0.1", 0), _Echo)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    real = socket.create_connection
    dialled: list[str] = []

    def connect(address: tuple[str, int], *args: Any, **kwargs: Any) -> socket.socket:
        if address[0] == "127.0.0.1":  # the test's own connection to the gate
            return real(address, *args, **kwargs)
        dialled.append(f"{address[0]}:{address[1]}")
        assert address[0] == PUBLIC, f"the gate connected to {address[0]}"
        return real(("127.0.0.1", server.server_address[1]), *args, **kwargs)

    monkeypatch.setattr(test_hosted.addresses, "resolve", test_hosted._resolve)
    monkeypatch.setattr(egress_gate.socket, "create_connection", connect)
    yield dialled
    server.shutdown()
    server.server_close()


def _ask(gate: EgressGate, request: str, then: bytes = b"") -> bytes:
    port = int(gate.address.rsplit(":", 1)[1])
    with socket.socket() as client:
        client.settimeout(5)
        client.connect(("127.0.0.1", port))
        client.sendall(request.encode())
        answer = client.recv(4096)
        if then and answer.startswith(b"HTTP/1.1 200"):
            client.sendall(then)
            answer += client.recv(4096)
        return answer


def test_a_public_registry_is_reached_at_the_address_that_was_checked(registry: list[str]) -> None:
    with EgressGate() as gate:
        answer = _ask(gate, "CONNECT public.example.com:443 HTTP/1.1\r\n\r\n", b"hello")
        assert answer.startswith(b"HTTP/1.1 200") and answer.endswith(b"registry says: hello")
        assert registry == [f"{PUBLIC}:443"] and gate.refused == set()


@pytest.mark.parametrize(
    "request_line",
    [
        "CONNECT inside.example.com:443 HTTP/1.1",  # a name that leads inside
        "CONNECT both.example.com:443 HTTP/1.1",  # one public address does not make it public
        "CONNECT metadata.example.com:443 HTTP/1.1",
        "CONNECT 10.0.0.5:443 HTTP/1.1",  # image: 10.0.0.5/x/y:1
        "CONNECT 169.254.169.254:443 HTTP/1.1",
        "CONNECT 127.0.0.1:443 HTTP/1.1",
        "CONNECT [::1]:443 HTTP/1.1",
        "CONNECT public.example.com:8080 HTTP/1.1",  # only HTTPS on its usual port
        "CONNECT public.example.com:22 HTTP/1.1",
        "CONNECT nowhere.invalid:443 HTTP/1.1",
        "GET http://10.0.0.5:8080/v2/ HTTP/1.1",  # an "insecure" registry over plain HTTP
        "GET http://public.example.com/v2/ HTTP/1.1",
        "POST / HTTP/1.1",
    ],
)
def test_everything_else_is_refused(registry: list[str], request_line: str) -> None:
    with EgressGate() as gate:
        answer = _ask(gate, f"{request_line}\r\nHost: x\r\n\r\n", b"hello")
        assert answer.startswith(b"HTTP/1.1 403"), answer
        assert registry == [] and len(gate.refused) == 1


def _scan(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> tuple[list[dict[str, str]], list[str]]:
    seen: list[dict[str, str]] = []
    said: list[str] = []

    async def run(command: list[str], env: dict[str, str], *_: Any, **__: Any) -> tuple[int, str]:
        seen.append(env)
        if "HTTPS_PROXY" in env:  # a scanner asking for an image on a private registry
            port = int(env["HTTPS_PROXY"].rsplit(":", 1)[1])
            with socket.create_connection(("127.0.0.1", port), 5) as client:
                client.sendall(b"CONNECT 10.0.0.5:443 HTTP/1.1\r\n\r\n")
                client.recv(100)
        return 1, "no report"

    async def progress(text: str) -> None:
        said.append(text)

    monkeypatch.setattr(runner, "run_process", run)
    monkeypatch.setattr(tools, "resolve", lambda name: tmp_path / name)
    asyncio.run(runner.scan(ApiClient(Configuration()), "c", tools.TOOLS, progress))
    return seen, said


def test_on_kubeiq_cloud_every_scanner_goes_out_through_the_gate(
    hosted_env: None, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    seen, said = _scan(monkeypatch, tmp_path)
    assert len(seen) == len(tools.TOOLS) >= 2
    for env in seen:
        assert env["HTTPS_PROXY"].startswith("http://127.0.0.1:")
        assert env["HTTPS_PROXY"] == env["https_proxy"] == env["HTTP_PROXY"] == env["http_proxy"]
        assert env["NO_PROXY"] == "127.0.0.1,localhost"
    assert any("public registries only: 10.0.0.5" in line for line in said)


def test_a_self_hosted_scan_is_not_sent_through_a_proxy(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    seen, said = _scan(monkeypatch, tmp_path)
    assert seen and not any("PROXY" in key.upper() for env in seen for key in env)
    assert not any("public registries only" in line for line in said)
