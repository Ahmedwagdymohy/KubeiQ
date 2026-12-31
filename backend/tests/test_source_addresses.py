"""May this install call the address of a log store or an MCP server
(``core.addresses.check_source_address``, ``KUBEIQ_ALLOW_PRIVATE_SOURCES``)."""

import ipaddress
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from kubeiq.core import addresses, public_https
from kubeiq.core.config import get_settings
from kubeiq.logsources import http

INSIDE = [
    "http://10.0.0.5:3100",
    "http://192.168.1.20",
    "https://172.16.4.4",
    "http://127.0.0.1:3100",
    "http://localhost:3100",
    "http://[::1]:3100",
    "https://[fd12:3456::7]",
    "http://100.64.0.9",  # shared address space, between a provider's machines
]


@pytest.fixture
def public_only(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setenv("KUBEIQ_ALLOW_PRIVATE_SOURCES", "false")
    get_settings.cache_clear()
    yield
    monkeypatch.delenv("KUBEIQ_ALLOW_PRIVATE_SOURCES")
    get_settings.cache_clear()


def test_a_self_hosted_install_reaches_sources_inside_its_network() -> None:
    assert get_settings().allow_private_sources is True
    for url in INSIDE:
        assert addresses.check_source_address(url, "A log store"), url
    assert str(http.check("http://127.0.0.1:3100")) == "127.0.0.1"


@pytest.mark.parametrize(
    "url", ["http://169.254.169.254/latest", "http://[fd00:ec2::254]", "http://0.0.0.0:3100"]
)
def test_metadata_addresses_are_refused_whatever_the_setting(url: str) -> None:
    with pytest.raises(addresses.AddressError, match="not an address an MCP server can be at"):
        addresses.check_source_address(url, "An MCP server")


def test_told_so_an_install_calls_public_addresses_only(
    public_only: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    for url in [*INSIDE, "http://169.254.10.10"]:
        with pytest.raises(addresses.AddressError):
            addresses.check_source_address(url, "A log store")
        with pytest.raises(http.SourceError):
            http.check(url)
    with pytest.raises(http.SourceError, match=r"10\.0\.0\.5 is not a public address"):
        http.check("http://10.0.0.5:3100")

    # Decided on what the name leads to, and every address it has must pass.
    leads_to = ["93.184.216.34"]
    monkeypatch.setattr(
        addresses, "resolve", lambda url: [ipaddress.ip_address(a) for a in leads_to]
    )
    assert str(http.check("https://logs.example.com")) == "93.184.216.34"
    leads_to.append("10.1.2.3")
    with pytest.raises(http.SourceError, match=r"logs\.example\.com is not a public address"):
        http.check("https://logs.example.com")
    with pytest.raises(http.SourceError, match="is not a public address"):
        http.call("GET", "https://logs.example.com", "/x", {}, seconds=2, max_bytes=100)
    leads_to[:] = ["::ffff:10.1.2.3"]  # a private address written as an IPv6 one
    with pytest.raises(http.SourceError, match="is not a public address"):
        http.check("https://logs.example.com")


def test_a_name_that_is_not_there_and_one_inside_get_the_same_answer(
    public_only: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    def said(leads_to: list[str]) -> str:
        def resolve(url: str) -> list[addresses.IPAddress]:
            if not leads_to:
                raise OSError("no such name")
            return [ipaddress.ip_address(a) for a in leads_to]

        monkeypatch.setattr(addresses, "resolve", resolve)
        with pytest.raises(addresses.AddressError) as refused:
            addresses.check_source_address("https://db.corp.example", "A log store")
        return str(refused.value)

    assert said([]) == said(["10.1.2.3"]) == said(["169.254.169.254"]) == said(["127.0.0.1"])
    assert "is not a public address" in said([])


class _Refuses(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        body = b"tenant acme-internal is not allowed on node 10.3.0.7"
        self.send_response(200 if self.path == "/ok" else 401)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: object) -> None:
        pass


@pytest.fixture
def store() -> Iterator[str]:
    server = HTTPServer(("127.0.0.1", 0), _Refuses)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()
    server.server_close()


def test_what_a_target_said_is_repeated_only_inside_your_own_network(
    store: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    said = http.call("GET", store, "/x", {}, seconds=5, max_bytes=1000)
    assert said.status == 401 and b"acme-internal" in said.body  # shown by the Test button

    monkeypatch.setenv("KUBEIQ_ALLOW_PRIVATE_SOURCES", "false")
    get_settings.cache_clear()
    try:
        # Reached here only because the test says this address is public.
        monkeypatch.setattr(public_https, "is_public", lambda address: True)
        refused = http.call("GET", store, "/x", {}, seconds=5, max_bytes=1000)
        assert (refused.status, refused.body) == (401, b"")
        assert http.call("GET", store, "/ok", {}, seconds=5, max_bytes=1000).body  # an answer
    finally:
        monkeypatch.delenv("KUBEIQ_ALLOW_PRIVATE_SOURCES")
        get_settings.cache_clear()
