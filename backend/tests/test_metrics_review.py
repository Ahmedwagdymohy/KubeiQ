"""Metrics: queries Prometheus accepts, addresses the install may call, secrets that stay put."""

import asyncio
import ipaddress
import json
import re
import time
from collections.abc import Iterator
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from kubernetes.client import ApiClient
from sqlalchemy import update

from kubeiq.clusters import kube
from kubeiq.core import addresses, config
from kubeiq.db.models import MetricsSourceRow
from kubeiq.db.session import get_sessionmaker
from kubeiq.metrics import client as metrics_client
from kubeiq.metrics import service
from kubeiq.metrics.client import PromSource, ServiceTransport, UrlTransport
from kubeiq.metrics.models import MetricsConfig, MetricsError
from kubeiq.metrics.tools import QUESTIONS, build_query, regex_literal
from tests.test_metrics import CLUSTER, SOURCE, vector
from tests.test_settings import KUBECONFIG

# --- PromQL as Prometheus reads it ---------------------------------------------------------------

# Escapes a double-quoted PromQL string may hold (Go's rules, which the PromQL lexer follows:
# prometheus/promql/parser/lex.go, lexEscape). Anything else is "unknown escape sequence".
_SIMPLE_ESCAPES = {
    "a": "\a", "b": "\b", "f": "\f", "n": "\n", "r": "\r", "t": "\t", "v": "\v",
    "\\": "\\", '"': '"', "'": "'",
}  # fmt: skip


def promql_strings(query: str) -> Iterator[str]:
    """Each double-quoted string of a query, unescaped the way Prometheus does it. Raises
    ``ValueError`` where Prometheus would refuse the query."""
    i = 0
    while i < len(query):
        if query[i] != '"':
            i += 1
            continue
        i += 1
        out = []
        while True:
            if i >= len(query):
                raise ValueError("unterminated quoted string")
            char = query[i]
            if char == '"':
                i += 1
                break
            if char == "\n":
                raise ValueError("unterminated quoted string")
            if char != "\\":
                out.append(char)
                i += 1
                continue
            escaped = query[i + 1 : i + 2]
            if escaped in _SIMPLE_ESCAPES:
                out.append(_SIMPLE_ESCAPES[escaped])
                i += 2
            elif escaped in ("x", "u", "U") or escaped.isdigit():
                digits = {"x": 2, "u": 4, "U": 8}.get(escaped, 3)
                start = i + (1 if escaped.isdigit() else 2)
                body = query[start : start + digits]
                out.append(chr(int(body, 8 if escaped.isdigit() else 16)))
                i = start + digits
            else:
                raise ValueError(f"unknown escape sequence {escaped!r}")
        yield "".join(out)


def matcher(query: str, label: str) -> str:
    """The unescaped value of ``label=~"..."`` in a query."""
    at = query.index(f"{label}=~") + len(label) + 2
    return next(promql_strings(query[at:]))


def test_the_reader_refuses_what_prometheus_refuses() -> None:
    assert list(promql_strings(r'{pod=~"a\\.b-.*"}')) == [r"a\.b-.*"]
    for bad in (r'{pod=~"my\-app-.*"}', r'{pod=~"web\.1.*"}', '{pod="open'):
        with pytest.raises(ValueError):
            list(promql_strings(bad))


NAMES = ["web", "my-app", "web.1", "a-b-c.d-e", "x" * 63, "api-v2.internal", "0-9"]


@pytest.mark.parametrize("name", NAMES)
@pytest.mark.parametrize("what", sorted(QUESTIONS))
@pytest.mark.parametrize("owner", [None, "pod", "workload"])
def test_every_built_query_is_valid_and_matches_only_its_pods(
    name: str, what: str, owner: str | None
) -> None:
    query = build_query(what, "shop", name, owner)
    strings = list(promql_strings(query))  # raises where Prometheus would answer 400
    assert "shop" in strings
    if owner == "pod":
        assert name in strings
        return
    regex = re.compile(matcher(query, "pod"))  # Prometheus anchors matchers: fullmatch
    own = f"{name}-7f9c-abcde" if owner == "workload" else f"{name}-0"
    assert regex.fullmatch(own)
    assert not regex.fullmatch("other-" + own)
    if "." in name:  # the dot is a dot, not "any character"
        assert not regex.fullmatch(own.replace(".", "x"))
    if owner == "workload":
        assert not regex.fullmatch(f"{name}hook-1")  # web never shows webhook's pods


def test_text_that_is_not_a_name_still_cannot_leave_its_string() -> None:
    hostile = 'a"} or up{x=~".*'
    written = f'pod=~"{regex_literal(hostile)}"'
    assert list(promql_strings(written)) == [r'a"\} or up\{x=~"\.\*']
    assert re.fullmatch(matcher(written, "pod"), hostile)


HOSTILE = ['a"} or up{x=~".*', "a\\b", 'a\\"} or up{x="', "a\nb", "a+b(c)[d]{e}|f^g$h?i*"]


@pytest.mark.parametrize("text", HOSTILE)
@pytest.mark.parametrize("what", sorted(QUESTIONS))
@pytest.mark.parametrize("owner", [None, "pod", "workload"])
def test_a_query_is_never_built_from_text_that_closes_its_own_string(
    text: str, what: str, owner: str | None
) -> None:
    """Found by sending the built queries to a real Prometheus (v3.5.0 on kind): an exact pod
    matcher and the namespace were written as given. Callers check names first; the builder
    must hold without them."""
    for query in (build_query(what, "shop", text, owner), build_query(what, text, "api", owner)):
        strings = list(promql_strings(query))  # raises where a string ends early or escapes badly
        outside = query
        for string in re.findall(r'"(?:[^"\\]|\\.)*"', query):
            outside = outside.replace(string, '""')
        # Outside its strings the query is the template's own text: nothing of ``text`` got out.
        assert " or " not in outside and "up{" not in outside, query
        assert outside.count("{") == outside.count("}"), query
        if owner == "pod" or query.startswith(build_query(what, text, "api", owner)[:1]):
            assert strings
    exact = build_query(what, "shop", text, "pod")
    assert text in list(promql_strings(exact))  # and it still means exactly that text


# --- Addresses -----------------------------------------------------------------------------------


def resolves_to(monkeypatch: pytest.MonkeyPatch, *ips: str) -> None:
    monkeypatch.setattr(addresses, "resolve", lambda url: [ipaddress.ip_address(i) for i in ips])


@pytest.fixture
def hosted(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setenv("KUBEIQ_ALLOW_PRIVATE_SOURCES", "false")
    config.get_settings.cache_clear()
    yield
    monkeypatch.delenv("KUBEIQ_ALLOW_PRIVATE_SOURCES")
    config.get_settings.cache_clear()


@pytest.mark.parametrize("ip", ["169.254.169.254", "fd00:ec2::254", "0.0.0.0", "224.0.0.1", "::"])  # noqa: S104
def test_some_addresses_are_never_called(monkeypatch: pytest.MonkeyPatch, ip: str) -> None:
    resolves_to(monkeypatch, "93.184.216.34", ip)  # one bad address among good ones is enough
    with pytest.raises(addresses.NotAllowedError):
        addresses.may_call("http://prom.example.com")


@pytest.mark.parametrize(
    "ip",
    [
        "127.0.0.1",
        "10.0.0.8",
        "192.168.1.5",
        "172.16.0.1",
        "::1",
        "100.64.0.1",
        "192.88.99.1",
        "198.18.0.1",
        "fc00::1",
    ],
)
def test_the_private_network_is_called_only_where_it_is_the_customer_s_own(
    monkeypatch: pytest.MonkeyPatch, ip: str
) -> None:
    resolves_to(monkeypatch, ip)
    assert addresses.may_call("http://prometheus.monitoring.svc:9090")  # self-hosted: yes
    monkeypatch.setenv("KUBEIQ_ALLOW_PRIVATE_SOURCES", "false")
    config.get_settings.cache_clear()
    try:
        with pytest.raises(addresses.NotAllowedError):
            addresses.may_call("http://prometheus.monitoring.svc:9090")
        resolves_to(monkeypatch, "93.184.216.34")
        assert addresses.may_call("https://prom.example.com")
    finally:
        monkeypatch.delenv("KUBEIQ_ALLOW_PRIVATE_SOURCES")
        config.get_settings.cache_clear()


async def test_hosted_refuses_a_private_metrics_address_before_any_request(
    monkeypatch: pytest.MonkeyPatch, hosted: None
) -> None:
    resolves_to(monkeypatch, "127.0.0.1")

    def never(request: httpx.Request) -> httpx.Response:
        raise AssertionError("no request may be made")

    source = MetricsConfig(mode="url", url="http://localhost:2019")
    with pytest.raises(MetricsError, match="not an address"):
        await PromSource(UrlTransport(source, None, httpx.MockTransport(never))).instant("up")


async def test_the_request_goes_to_the_address_that_was_checked(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The name is looked up once. A second answer (DNS rebinding) is never asked for."""
    asked = 0

    def once(url: str) -> list[addresses.IPAddress]:
        nonlocal asked
        asked += 1
        return [ipaddress.ip_address("93.184.216.34" if asked == 1 else "169.254.169.254")]

    monkeypatch.setattr(addresses, "resolve", once)
    seen: list[httpx.Request] = []

    def answer(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, content=vector(({}, 1)))

    source = MetricsConfig(mode="url", url="https://prom.example.com:8443/prometheus")
    await PromSource(UrlTransport(source, None, httpx.MockTransport(answer))).instant("up")
    request = seen[0]
    assert asked == 1
    assert request.url.host == "93.184.216.34" and request.url.port == 8443
    assert request.url.path == "/prometheus/api/v1/query"
    assert request.headers["host"] == "prom.example.com:8443"
    assert request.extensions["sni_hostname"] == "prom.example.com"  # the certificate's name

    resolves_to(monkeypatch, "2001:db8::5")
    base, named, extensions = metrics_client._pinned(
        "http://prom.example.com", ipaddress.ip_address("2001:db8::5")
    )
    assert base == "http://[2001:db8::5]" and named == {"Host": "prom.example.com"}
    assert extensions == {}


# --- Answers that are too large or not an answer ------------------------------------------------


class _Raw:
    def __init__(self, chunks: int) -> None:
        self.chunks, self.read, self.released = chunks, 0, False

    def stream(self, size: int, decode_content: bool = True) -> Iterator[bytes]:
        for _ in range(self.chunks):
            self.read += 1
            yield b"x" * (1024 * 1024)

    closed = False

    def close(self) -> None:
        self.closed = True

    def release_conn(self) -> None:
        self.released = self.closed  # a connection with an answer still coming is not reused


async def test_a_service_s_answer_is_dropped_at_the_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    raw = _Raw(chunks=500)
    monkeypatch.setattr(kube, "open_stream", lambda *a, **k: raw)
    source = MetricsConfig(mode="service", namespace="monitoring", service="prom", port=9090)
    with pytest.raises(MetricsError, match="too large"):
        await ServiceTransport(ApiClient(), source).get("/api/v1/query", [("query", "up")])
    assert raw.read == metrics_client.MAX_BYTES // (1024 * 1024) + 1  # stopped, not read to the end
    assert raw.released


@pytest.mark.parametrize(
    "body",
    [
        {"status": "success", "data": []},
        {"status": "success", "data": "x"},
        {"status": "success", "data": {"resultType": "vector", "result": [1, "x", None]}},
        {"status": "success", "data": {"resultType": "matrix", "result": [{"values": 5}]}},
        {"status": "success", "data": {"resultType": "vector", "result": [{"metric": []}]}},
        {"status": "success", "warnings": 7, "data": {"resultType": "vector", "result": []}},
    ],
)
def test_an_answer_shaped_almost_like_prometheus_is_an_error_or_empty(body: Any) -> None:
    try:
        result = metrics_client._parse("up", json.dumps(body).encode())
    except MetricsError:
        return
    assert all(not s.points for s in result.series)


# --- What is saved for one server stays with it -------------------------------------------------


def test_a_saved_token_is_never_sent_to_another_address(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    client.post("/api/v1/settings/kubeconfigs", json={"name": "staging", "content": KUBECONFIG})
    where = {"cluster_id": CLUSTER}
    assert client.put("/api/v1/metrics/source", params=where, json=SOURCE).status_code == 200
    built: list[tuple[MetricsConfig, str | None]] = []

    def build(source: MetricsConfig, secret: str | None, api: Any) -> PromSource:
        built.append((source, secret))
        raise MetricsError("stop here")

    monkeypatch.setattr(service, "build", build)
    test = "/api/v1/metrics/source/test"
    # The same server: the saved token is used. Another path on it is the same server.
    same = {"config": {**SOURCE["config"], "url": "https://prom.example.com/tenant-a"}}
    client.post(test, params=where, json=same)
    assert built[-1][1] == "tok-123456"

    for elsewhere in (
        "https://evil.example.com",
        "http://prom.example.com",  # the same name without TLS
        "https://prom.example.com:8443",
    ):
        moved = {"config": {**SOURCE["config"], "url": elsewhere}}
        tried = client.post(test, params=where, json=moved).json()
        assert tried["ok"] is False and "Enter the token" in tried["detail"]
        saved = client.put("/api/v1/metrics/source", params=where, json=moved)
        assert saved.status_code == 422 and "Enter the token" in saved.json()["detail"]
    assert len(built) == 1  # nothing was built for the other addresses
    # Typed again, it goes where the admin says.
    again = {"config": {**SOURCE["config"], "url": "https://evil.example.com"}, "secret": "new"}
    client.post(test, params=where, json=again)
    assert built[-1][1] == "new"
    # Every test is in Activity with the address it went to.
    tests = [e for e in client.get("/api/v1/audit").json() if e["action"] == "metrics.source.test"]
    assert {e["target"] for e in tests} == {
        "https://prom.example.com/tenant-a",
        "https://evil.example.com",
    }


async def test_a_token_whose_saved_address_cannot_be_read_goes_nowhere(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    client.post("/api/v1/settings/kubeconfigs", json={"name": "staging", "content": KUBECONFIG})
    where = {"cluster_id": CLUSTER}
    assert client.put("/api/v1/metrics/source", params=where, json=SOURCE).status_code == 200
    async with get_sessionmaker()() as session:
        await session.execute(update(MetricsSourceRow).values(config={"mode": "nonsense"}))
        await session.commit()
    built: list[str | None] = []

    def build(source: MetricsConfig, secret: str | None, api: Any) -> PromSource:
        built.append(secret)
        raise MetricsError("stop here")

    monkeypatch.setattr(service, "build", build)
    moved = {"config": {**SOURCE["config"], "url": "https://evil.example.com"}}
    tried = client.post("/api/v1/metrics/source/test", params=where, json=moved).json()
    assert tried["ok"] is False and "Enter the token again" in tried["detail"]
    saved = client.put("/api/v1/metrics/source", params=where, json=moved)
    assert saved.status_code == 422 and built == []
    # Typed again it is saved, and the old token is gone with the old record.
    assert (
        client.put(
            "/api/v1/metrics/source", params=where, json=moved | {"secret": "new-token"}
        ).status_code
        == 200
    )
    client.post("/api/v1/metrics/source/test", params=where, json=moved)
    assert built == ["new-token"]


class _Trickle(httpx.AsyncByteStream):
    async def __aiter__(self) -> Any:
        while True:
            await asyncio.sleep(0.05)
            yield b" "


async def test_an_answer_that_never_ends_is_left_at_the_deadline(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A byte now and then passes every per-read timeout. The whole read has its own."""
    resolves_to(monkeypatch, "93.184.216.34")
    monkeypatch.setattr(metrics_client, "TIMEOUT", 0.3)
    slow = httpx.MockTransport(lambda request: httpx.Response(200, stream=_Trickle()))
    source = MetricsConfig(mode="url", url="https://prom.example.com")
    began = time.monotonic()
    with pytest.raises(MetricsError, match="did not answer within"):
        await UrlTransport(source, None, slow).get("/api/v1/query", [("query", "up")])
    assert time.monotonic() - began < 3

    class Slow(_Raw):
        def stream(self, size: int, decode_content: bool = True) -> Iterator[bytes]:
            while True:
                time.sleep(0.05)
                self.read += 1
                yield b" "

    raw = Slow(chunks=0)
    monkeypatch.setattr(kube, "open_stream", lambda *a, **k: raw)
    inside = MetricsConfig(mode="service", namespace="monitoring", service="prom", port=9090)
    with pytest.raises(MetricsError, match="did not answer within"):
        await ServiceTransport(ApiClient(), inside).get("/api/v1/query", [("query", "up")])
    reads = raw.read
    await asyncio.sleep(0.3)
    assert raw.read <= reads + 1 and raw.released  # the reading thread stopped as well


async def test_header_values_are_stored_encrypted_and_never_returned(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    client.post("/api/v1/settings/kubeconfigs", json={"name": "staging", "content": KUBECONFIG})
    where = {"cluster_id": CLUSTER}
    source = {
        "config": {
            "mode": "url",
            "url": "https://mimir.example.com",
            "headers": {"X-Api-Key": "key-abcdef", "X-Scope-OrgID": "team-a"},
        }
    }
    saved = client.put("/api/v1/metrics/source", params=where, json=source)
    assert saved.status_code == 200, saved.text
    assert saved.json()["config"]["headers"] == {"X-Api-Key": "", "X-Scope-OrgID": ""}
    shown = client.get("/api/v1/metrics/source", params=where)
    assert "key-abcdef" not in shown.text and "team-a" not in shown.text

    async with get_sessionmaker()() as session:
        row = await session.get(MetricsSourceRow, ("default", CLUSTER))
        assert row is not None
        assert "key-abcdef" not in json.dumps(row.config)
        assert all(v.startswith("enc:") for v in row.config["headers"].values())
        usable = service._config(row)
        assert usable is not None and usable.headers["X-Api-Key"] == "key-abcdef"

    # The form sends the names back with empty values: the saved values are kept.
    kept = {"config": {**source["config"], "headers": {"X-Api-Key": "", "X-Scope-OrgID": "team-b"}}}
    assert client.put("/api/v1/metrics/source", params=where, json=kept).status_code == 200
    async with get_sessionmaker()() as session:
        row = await session.get(MetricsSourceRow, ("default", CLUSTER))
        assert row is not None
        usable = service._config(row)
        assert usable is not None
        assert usable.headers == {"X-Api-Key": "key-abcdef", "X-Scope-OrgID": "team-b"}
    # ... but not for another server, and not for a header that was never saved.
    moved = {"config": {**kept["config"], "url": "https://evil.example.com"}}
    assert client.put("/api/v1/metrics/source", params=where, json=moved).status_code == 422
    new = {"config": {**source["config"], "headers": {"X-New": ""}}}
    assert client.put("/api/v1/metrics/source", params=where, json=new).status_code == 422


# --- Discovery -----------------------------------------------------------------------------------


def test_look_alikes_never_push_the_usual_prometheus_off_the_list(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from kubernetes.client import (
        V1ObjectMeta,
        V1Service,
        V1ServiceList,
        V1ServicePort,
        V1ServiceSpec,
    )

    def named(namespace: str, name: str) -> V1Service:
        return V1Service(
            metadata=V1ObjectMeta(name=name, namespace=namespace),
            spec=V1ServiceSpec(ports=[V1ServicePort(name="web", port=9090)]),
        )

    fakes = [named(f"a-{i:02d}", "prometheus-operated") for i in range(30)]
    real = [named("monitoring", "prometheus-operated"), named("monitoring", "prometheus-k8s")]

    class Core:
        def __init__(self, api: Any) -> None: ...

        def list_service_for_all_namespaces(self, **_: Any) -> V1ServiceList:
            return V1ServiceList(items=[*fakes, *real])

    monkeypatch.setattr(service, "CoreV1Api", Core)
    found = service._discover(ApiClient())
    assert [(c.namespace, c.service) for c in found[:2]] == [
        ("monitoring", "prometheus-operated"),
        ("monitoring", "prometheus-k8s"),
    ]
    assert len(found) == 32  # and the others are still offered
