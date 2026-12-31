"""ADR 0042: Prometheus-compatible metrics as evidence, bounded and inside the user's access."""

import json
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from kubeiq.agent.evidence import resolve
from kubeiq.collectors.models import (
    Condition,
    ContainerSnapshot,
    EvidenceBundle,
    MetricFact,
    PodSnapshot,
    Scope,
    ServiceSnapshot,
    WorkloadSnapshot,
)
from kubeiq.detectors.correlate import correlate
from kubeiq.detectors.registry import run_detectors
from kubeiq.metrics import evidence, service
from kubeiq.metrics.client import PromSource, UrlTransport, step_for
from kubeiq.metrics.models import (
    MAX_POINTS,
    MAX_SERIES,
    MetricsConfig,
    MetricsError,
    QueryResult,
    Series,
)
from kubeiq.metrics.tools import MetricTools, build_query, specs
from kubeiq.usage.history import UsagePoint, thin
from tests.test_settings import KUBECONFIG

NOW = datetime(2026, 12, 31, 12, 0, tzinfo=UTC)
CLUSTER = "upload:staging/staging"


def vector(*items: tuple[dict[str, str], float]) -> bytes:
    result = [{"metric": labels, "value": [NOW.timestamp(), str(v)]} for labels, v in items]
    return json.dumps(
        {"status": "success", "data": {"resultType": "vector", "result": result}}
    ).encode()


def matrix(labels: dict[str, str], values: list[float], step: int = 30) -> bytes:
    start = NOW.timestamp() - step * len(values)
    points = [[start + i * step, str(v)] for i, v in enumerate(values)]
    data = {"resultType": "matrix", "result": [{"metric": labels, "values": points}]}
    return json.dumps({"status": "success", "data": data}).encode()


class Answers:
    """A transport that answers by what the query contains, and remembers what was asked."""

    def __init__(self, answers: dict[str, bytes] | None = None) -> None:
        self.answers = answers or {}
        self.asked: list[tuple[str, dict[str, str]]] = []

    async def get(self, path: str, params: list[tuple[str, str]]) -> bytes:
        asked = dict(params)
        self.asked.append((path, asked))
        for part, body in self.answers.items():
            if part in asked["query"]:
                return body
        return vector()


def source(answers: dict[str, bytes] | None = None) -> tuple[PromSource, Answers]:
    transport = Answers(answers)
    return PromSource(transport), transport


# --- The client --------------------------------------------------------------------------------


async def test_only_the_two_read_endpoints_are_called_with_a_time_limit() -> None:
    prom, transport = source()
    await prom.instant("up")
    await prom.range("up", NOW - timedelta(hours=1), NOW)
    assert [path for path, _ in transport.asked] == ["/api/v1/query", "/api/v1/query_range"]
    assert all(params["timeout"] == "12s" for _, params in transport.asked)
    assert transport.asked[1][1]["step"] == "15"


def test_a_long_range_gets_a_wider_step_instead_of_more_points() -> None:
    month = step_for(NOW - timedelta(days=30), NOW, None)
    assert month * MAX_POINTS >= timedelta(days=30).total_seconds()
    assert step_for(NOW - timedelta(minutes=5), NOW, None) == 15
    assert step_for(NOW - timedelta(hours=1), NOW, 300) == 300


async def test_results_are_cut_to_a_number_of_series_and_points() -> None:
    many = vector(*(({"pod": f"p{i}"}, 1.0) for i in range(MAX_SERIES + 30)))
    prom, _ = source({"many": many, "long": matrix({"pod": "a"}, [1.0] * (MAX_POINTS + 100))})
    result = await prom.instant("many")
    assert len(result.series) == MAX_SERIES and result.truncated
    assert len((await prom.instant("long")).series[0].points) == MAX_POINTS


async def test_label_values_are_masked_like_other_evidence() -> None:
    labels = {"pod": "web-1", "dsn": "postgres://app:hunter2@db/shop", "x" * 200: "y" * 900}
    prom, _ = source({"up": vector((labels, 1.0))})
    [series] = (await prom.instant("up")).series
    assert "hunter2" not in json.dumps(series.labels)
    assert all(len(k) <= 80 and len(v) <= 200 for k, v in series.labels.items())


async def test_numbers_that_are_not_numbers_are_left_out() -> None:
    body = json.dumps(
        {
            "status": "success",
            "data": {
                "resultType": "matrix",
                "result": [{"metric": {}, "values": [[1, "NaN"], [2, "+Inf"], [3, "4.5"], ["x"]]}],
            },
        }
    ).encode()
    prom, _ = source({"q": body})
    assert (await prom.instant("q")).series[0].points == [(3.0, 4.5)]


@pytest.mark.parametrize(
    ("body", "said"),
    [
        (b"<html>login</html>", "did not answer like a Prometheus API"),
        (
            b'{"status":"error","error":"parse error: token=abcdefghijklmnopqrstuvwxyz012345"}',
            "parse error",
        ),
        (
            b'{"status":"success","data":{"resultType":"string","result":[1,"x"]}}',
            "numbers over time",
        ),
    ],
)
async def test_an_answer_that_is_not_a_result_is_an_error_a_person_can_read(
    body: bytes, said: str
) -> None:
    prom, _ = source({"q": body})
    with pytest.raises(MetricsError, match=said):
        await prom.instant("q")


async def test_empty_and_oversized_queries_never_leave() -> None:
    prom, transport = source()
    for query in ("  ", "x" * 2001):
        with pytest.raises(MetricsError):
            await prom.instant(query)
    assert transport.asked == []


def _config(**more: Any) -> MetricsConfig:
    return MetricsConfig(mode="url", url="https://prom.example.com/", **more)


async def test_a_direct_address_sends_the_sign_in_and_follows_no_redirect(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import ipaddress

    from kubeiq.core import addresses

    monkeypatch.setattr(addresses, "resolve", lambda url: [ipaddress.ip_address("10.0.0.8")])
    seen: list[httpx.Request] = []

    def answer(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if "redirect" in str(request.url):
            return httpx.Response(302, headers={"location": "http://169.254.169.254/"})
        return httpx.Response(200, content=vector(({"job": "kubelet"}, 3)))

    transport = httpx.MockTransport(answer)
    config = _config(auth="bearer", headers={"X-Scope-OrgID": "team-a"})
    prom = PromSource(UrlTransport(config, "s3cret-token", transport))
    assert (await prom.instant("count(up)")).series[0].last == 3
    request = seen[0]
    # To the address that was checked, as the host the admin named (ADR 0042).
    assert str(request.url).startswith("https://10.0.0.8/api/v1/query?")
    assert request.headers["host"] == "prom.example.com"
    assert request.headers["authorization"] == "Bearer s3cret-token"
    assert request.headers["x-scope-orgid"] == "team-a"

    with pytest.raises(MetricsError, match="redirects elsewhere"):
        await PromSource(UrlTransport(_config(), None, transport)).instant("redirect")


async def test_a_cloud_metadata_address_is_refused_before_any_request(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import ipaddress

    from kubeiq.core import addresses

    monkeypatch.setattr(addresses, "resolve", lambda url: [ipaddress.ip_address("169.254.169.254")])

    def never(request: httpx.Request) -> httpx.Response:
        raise AssertionError("no request may be made")

    prom = PromSource(UrlTransport(_config(), None, httpx.MockTransport(never)))
    with pytest.raises(MetricsError, match="not an address"):
        await prom.instant("up")


@pytest.mark.parametrize(
    "bad",
    [
        {"mode": "url"},
        {"mode": "url", "url": "ftp://prom"},
        {"mode": "url", "url": "https://user:pass@prom.example.com"},
        {"mode": "url", "url": "https://prom.example.com/?x=1"},
        {"mode": "url", "url": "https://p.example.com", "headers": {"Host": "evil"}},
        {"mode": "url", "url": "https://p.example.com", "headers": {"Authorization": "x"}},
        {"mode": "url", "url": "https://p.example.com", "headers": {"X-A": "a\r\nX-B: b"}},
        {"mode": "url", "url": "https://p.example.com", "auth": "basic"},
        {"mode": "service", "namespace": "monitoring", "service": "prometheus"},
        {"mode": "service", "namespace": "../kube-system", "service": "p", "port": 9090},
        {"mode": "service", "namespace": "m", "service": "p", "port": 9090, "auth": "bearer"},
        {"mode": "service", "namespace": "m", "service": "p", "port": 9090, "path_prefix": "/../x"},
    ],
)
def test_a_source_that_could_reach_elsewhere_is_refused(bad: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        MetricsConfig.model_validate(bad)


def test_the_address_is_tidied() -> None:
    assert _config().url == "https://prom.example.com"
    grafana = MetricsConfig(mode="url", url="https://x.grafana.net/api/prom/api/v1")
    assert grafana.url == "https://x.grafana.net/api/prom"


# --- Evidence and rules ------------------------------------------------------------------------


def pod(name: str = "web-7f9c-a", **container: Any) -> PodSnapshot:
    fields: dict[str, Any] = {
        "name": "app",
        "image": "shop/web:2",
        "state": "running",
        "ready": True,
    }
    return PodSnapshot(
        ref=f"Pod/shop/{name}",
        name=name,
        namespace="shop",
        phase="Running",
        owner="ReplicaSet/web-7f9c",
        labels={"app": "web", "pod-template-hash": "7f9c"},
        unhealthy=bool(container.pop("unhealthy", False)),
        containers=[ContainerSnapshot(**(fields | container))],
    )


def bundle(*pods: PodSnapshot, **more: Any) -> EvidenceBundle:
    scope = Scope(cluster_id=CLUSTER, namespace="shop")
    return EvidenceBundle(scope=scope, collected_at=NOW, pods=list(pods), **more)


async def test_throttling_becomes_a_finding_with_its_query_and_a_complete_fix() -> None:
    b = bundle(pod(limits={"cpu": "200m"}), pod("other-1"))
    labels = {"namespace": "shop", "pod": "web-7f9c-a", "container": "app"}
    gone = {"namespace": "shop", "pod": "web-old", "container": "app"}
    prom, transport = source({"cfs_throttled": vector((labels, 0.62), (gone, 0.9))})
    b.metrics = await evidence.gather(prom, b)

    [fact] = b.metrics
    assert (fact.kind, fact.ref, fact.value) == ("cpu_throttling", "Pod/shop/web-7f9c-a", 0.62)
    asked = transport.asked[0][1]["query"]
    assert 'namespace="shop"' in asked and "> 0.25" in asked

    [incident] = correlate(run_detectors(b))
    root = incident.root
    assert incident.workload == "Deployment/shop/web" and root.type == "CPUThrottled"
    assert root.cause == "CPU limit 200m is too low: container 'app' is throttled 62% of the time"
    assert root.commands == [
        "kubectl set resources deployment/web -c app --limits=cpu=400m -n shop"
    ]
    assert not incident.needs_ai
    assert root.details["metric_query"] == fact.query
    # The proof a person sees names the metric.
    proof = resolve(root, b)
    assert any(item.title == "What the metrics say" and "62%" in item.text for item in proof)


def test_light_throttling_and_containers_without_a_limit_are_not_reported() -> None:
    def fact(value: float) -> MetricFact:
        return MetricFact(
            kind="cpu_throttling",
            ref="Pod/shop/web-7f9c-a",
            container="app",
            value=value,
            query="q",
        )

    assert run_detectors(bundle(pod(limits={"cpu": "200m"}), metrics=[fact(0.2)])) == []
    assert run_detectors(bundle(pod(), metrics=[fact(0.9)])) == []


async def test_memory_growth_before_an_oom_kill_is_added_to_the_rule_s_own_finding() -> None:
    killed = pod(
        unhealthy=True, state="waiting", reason="CrashLoopBackOff", last_reason="OOMKilled",
        restart_count=3, ready=False, limits={"memory": "256Mi"},
    )  # fmt: skip
    b = bundle(killed)
    without = run_detectors(b)[0]
    climb = [40e6 + i * 1.8e6 for i in range(110)] + [12e6, 14e6]  # 55 minutes up, then a restart
    prom, transport = source(
        {"working_set": matrix({"pod": killed.name, "container": "app"}, climb)}
    )
    b.metrics = await evidence.gather(prom, b)

    [fact] = [f for f in b.metrics if f.kind == "memory_trend"]
    assert 50 <= fact.value <= 56
    oom = next(f for f in run_detectors(b) if f.type == "OOMKilled")
    # The cause is the rule's own, word for word: Team Memory's signature must not move.
    assert oom.cause == without.cause == "Memory limit 256Mi is too low (container OOMKilled)"
    assert "grew steadily from 38Mi to 225Mi" in oom.details["metric"]
    assert "look for a leak" in (oom.fix or "")
    assert oom.commands == without.commands
    asked = next(p["query"] for _, p in transport.asked if "working_set" in p["query"])
    assert 'pod="web-7f9c-a",container="app"' in asked


def test_a_jump_to_the_limit_reads_differently_from_a_leak() -> None:
    sudden = evidence.trend(Series(labels={}, points=[(0, 5e6), (30, 250e6), (60, 4e6), (90, 6e6)]))
    assert sudden is not None and sudden[0] <= 1
    assert evidence.trend(Series(labels={}, points=[(0, 1.0)])) is None


def rolled(minutes_ago: int) -> WorkloadSnapshot:
    return WorkloadSnapshot(
        ref="Deployment/shop/web", kind="Deployment", name="web", namespace="shop",
        desired=2, ready=2, available=2, updated=2, labels={"app": "web"}, selector={"app": "web"},
        conditions=[
            Condition(
                type="Progressing", status="True", reason="NewReplicaSetAvailable",
                since=NOW - timedelta(minutes=minutes_ago),
            )
        ],
    )  # fmt: skip


class Errors(Answers):
    """5xx share: ``before`` when asked about a time before the rollout, ``after`` for now."""

    def __init__(self, before: float, after: float, metric: str) -> None:
        super().__init__()
        self.before, self.after, self.metric = before, after, metric

    async def get(self, path: str, params: list[tuple[str, str]]) -> bytes:
        asked = dict(params)
        self.asked.append((path, asked))
        if self.metric not in asked["query"] or "exported_" in asked["query"]:
            return vector()
        past = float(asked.get("time", NOW.timestamp())) < NOW.timestamp() - 60
        return vector(({}, self.before if past else self.after))


async def test_errors_that_rose_after_a_rollout_point_at_the_rollout() -> None:
    web = ServiceSnapshot(
        ref="Service/shop/web",
        name="web",
        namespace="shop",
        type="ClusterIP",
        selector={"app": "web"},
    )
    b = bundle(pod(), workloads=[rolled(12)], services=[web])
    transport = Errors(0.002, 0.14, "nginx_ingress_controller_requests")
    b.metrics = await evidence.gather(PromSource(transport), b)

    [incident] = correlate(run_detectors(b))
    assert incident.root.type == "ErrorsAfterRollout"
    assert incident.root.cause == "5xx answers rose from 0% to 14% after the rollout at 11:48 UTC"
    assert incident.root.commands == ["kubectl rollout undo deployment/web -n shop"]
    assert incident.needs_ai  # a lead for the model, not a verdict
    assert 'service="web"' in incident.root.details["metric_query"]


@pytest.mark.parametrize(
    ("before", "after", "minutes_ago"),
    [
        (0.12, 0.14, 12),  # it failed like this before the rollout too
        (0.0, 0.02, 12),  # under the floor
        (0.0, 0.5, 240),  # the rollout was hours ago
        (0.0, 0.5, 1),  # too fresh to have five minutes of requests
    ],
)
async def test_errors_are_not_blamed_on_a_rollout_without_a_before_and_after(
    before: float, after: float, minutes_ago: int
) -> None:
    b = bundle(pod(), workloads=[rolled(minutes_ago)])
    b.metrics = await evidence.gather(PromSource(Errors(before, after, "istio_requests_total")), b)
    assert run_detectors(b) == []


async def test_a_broken_metrics_source_never_ends_a_scan() -> None:
    class Broken:
        async def instant(self, query: str, at: datetime | None = None) -> QueryResult:
            raise MetricsError("The endpoint did not answer")

        async def range(self, *args: Any) -> QueryResult:
            raise RuntimeError("boom")

    killed = pod(unhealthy=True, last_reason="OOMKilled", limits={"memory": "64Mi"})
    assert await evidence.gather(Broken(), bundle(killed, workloads=[rolled(10)])) == []


def test_names_that_could_break_out_of_a_query_are_never_put_in_one() -> None:
    assert not evidence._safe('web"} or up{x="')
    assert evidence._safe("web-7f9c-a", "shop")


# --- The model's tools -------------------------------------------------------------------------


class Other:
    async def run(self, name: str, arguments: dict[str, Any]) -> str:
        return f"other:{name}"


async def test_a_scoped_scan_gets_only_the_namespaced_tool() -> None:
    assert [s["function"]["name"] for s in specs({"shop"})] == ["workload_metrics"]
    assert [s["function"]["name"] for s in specs(None)] == ["workload_metrics", "query_metrics"]
    prom, transport = source(
        {"working_set": matrix({"pod": "web-1", "container": "app"}, [1e6, 2e6, 3e6, 4e6])}
    )
    tools = MetricTools(Other(), prom, {"shop"})

    ok = json.loads(
        await tools.run(
            "workload_metrics", {"namespace": "shop", "pod_prefix": "web", "what": "memory"}
        )
    )
    assert ok["series"][0]["max"] == 4e6 and ok["unit"].startswith("Memory")
    assert 'namespace="shop",pod=~"web.*"' in transport.asked[0][1]["query"]

    asked = len(transport.asked)
    refused = [
        await tools.run(
            "workload_metrics", {"namespace": "billing", "pod_prefix": "web", "what": "cpu"}
        ),
        await tools.run("query_metrics", {"promql": 'up{namespace="billing"}'}),
        await tools.run(
            "workload_metrics", {"namespace": "shop", "pod_prefix": 'x"} or up{a="', "what": "cpu"}
        ),
        await tools.run(
            "workload_metrics", {"namespace": "shop", "pod_prefix": "web", "what": "secrets"}
        ),
        await tools.run("workload_metrics", {"namespace": "shop"}),
    ]
    assert all(r.startswith("error:") for r in refused)
    assert len(transport.asked) == asked  # nothing was asked of the endpoint
    assert await tools.run("describe_pod", {}) == "other:describe_pod"


async def test_a_whole_cluster_scan_may_query_freely_and_gets_a_short_answer() -> None:
    prom, transport = source(
        {"http_requests": matrix({"code": "500"}, [float(i) for i in range(200)])}
    )
    tools = MetricTools(Other(), prom, None)
    out = json.loads(
        await tools.run("query_metrics", {"promql": "rate(http_requests[5m])", "minutes": 99999})
    )
    assert len(out["series"][0]["points_oldest_first"]) <= 12
    span = float(transport.asked[0][1]["end"]) - float(transport.asked[0][1]["start"])
    assert span == 24 * 3600  # a day at most
    empty = json.loads(await tools.run("query_metrics", {"promql": "nothing"}))
    assert "No data" in empty["note"]


def test_queries_for_charts_are_built_from_names_only() -> None:
    assert build_query("cpu", "shop", "web").count('namespace="shop"') == 1
    # In the query the dot is written \\\\. : PromQL unescapes it to the regex \\. (see
    # tests/test_metrics_review.py, which reads the queries the way Prometheus does).
    assert 'pod=~"web\\\\.1.*"' in build_query("memory", "shop", "web.1")
    assert 'pod="web-1"' in build_query("cpu", "shop", "web-1", "pod")
    # A workload's pods are "name-...": Deployment web never shows the pods of webhook.
    assert 'pod=~"web-.*"' in build_query("cpu", "shop", "web", "workload")


# --- The API -----------------------------------------------------------------------------------

SOURCE = {
    "config": {"mode": "url", "url": "https://prom.example.com", "auth": "bearer"},
    "secret": "tok-123456",
}


def test_admins_save_a_source_and_never_get_its_secret_back(client: TestClient) -> None:
    client.post("/api/v1/settings/kubeconfigs", json={"name": "staging", "content": KUBECONFIG})
    where = {"cluster_id": CLUSTER}
    assert client.get("/api/v1/metrics/source", params=where).json() is None
    assert client.get("/api/v1/metrics/status", params=where).json() == {"connected": False}

    saved = client.put("/api/v1/metrics/source", params=where, json=SOURCE)
    assert saved.status_code == 200, saved.text
    assert saved.json()["secret_set"] is True and saved.json()["updated_by"] == "admin"
    assert "tok-123456" not in saved.text
    assert "tok-123456" not in client.get("/api/v1/metrics/source", params=where).text
    assert client.get("/api/v1/metrics/status", params=where).json() == {"connected": True}

    # Saving again without a secret keeps it; switching sign-in off forgets it.
    client.put("/api/v1/metrics/source", params=where, json={"config": SOURCE["config"]})
    assert client.get("/api/v1/metrics/source", params=where).json()["secret_set"] is True
    plain = {"config": {"mode": "url", "url": "https://prom.example.com"}}
    assert (
        client.put("/api/v1/metrics/source", params=where, json=plain).json()["secret_set"] is False
    )

    actions = [e["action"] for e in client.get("/api/v1/audit").json()]
    assert actions.count("metrics.source.save") == 3
    assert client.delete("/api/v1/metrics/source", params=where).status_code == 204
    assert client.delete("/api/v1/metrics/source", params=where).status_code == 404
    unknown = client.put("/api/v1/metrics/source", params={"cluster_id": "nope"}, json=SOURCE)
    assert unknown.status_code == 404


def viewer_of_shop(client: TestClient) -> TestClient:
    user = client.post("/api/v1/users", json={"username": "viewer", "password": "viewer-pass"})
    client.post(
        "/api/v1/projects",
        json={
            "name": "Shop",
            "scopes": [{"cluster_id": CLUSTER, "namespaces": ["shop"]}],
            "members": [{"user_id": user.json()["id"], "role": "viewer"}],
        },
    )
    viewer = TestClient(client.app)
    viewer.post("/api/v1/auth/login", json={"username": "viewer", "password": "viewer-pass"})
    return viewer


def test_history_is_limited_to_namespaces_the_user_may_read(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    prom, transport = source(
        {"cpu_usage": matrix({"pod": "web-1", "container": "app"}, [0.1, 0.2])}
    )

    async def fake_source(*_: Any) -> PromSource:
        return prom

    monkeypatch.setattr(service, "source_for", fake_source)
    viewer = viewer_of_shop(client)
    where = {"cluster_id": CLUSTER, "pod": "web", "what": "cpu"}

    ok = viewer.get("/api/v1/metrics/history", params=where | {"namespace": "shop"})
    assert ok.status_code == 200, ok.text
    assert ok.json()["series"][0]["points"][-1][1] == 0.2 and "cores" in ok.json()["unit"]
    assert 'namespace="shop"' in transport.asked[0][1]["query"]

    assert (
        viewer.get("/api/v1/metrics/history", params=where | {"namespace": "billing"}).status_code
        == 403
    )
    bad = viewer.get("/api/v1/metrics/history", params=where | {"namespace": "shop", "pod": 'x"}'})
    assert bad.status_code == 422
    assert len(transport.asked) == 1
    # Only admins see or change where metrics come from.
    for call in (
        viewer.get("/api/v1/metrics/source", params={"cluster_id": CLUSTER}),
        viewer.put("/api/v1/metrics/source", params={"cluster_id": CLUSTER}, json=SOURCE),
        viewer.post("/api/v1/metrics/source/test", params={"cluster_id": CLUSTER}, json=SOURCE),
        viewer.get("/api/v1/metrics/discover", params={"cluster_id": CLUSTER}),
    ):
        assert call.status_code == 403


def test_the_test_button_says_what_the_endpoint_has(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    prom, _ = source(
        {
            "count(up)": vector(({}, 14)),
            "container_cpu_usage": vector(({}, 300)),
            "cfs_periods": vector(({}, 0)),
        }
    )
    monkeypatch.setattr(service, "build", lambda *_: prom)
    result = client.post("/api/v1/metrics/source/test", params={"cluster_id": CLUSTER}, json=SOURCE)
    assert result.json() == {
        "ok": True, "detail": None, "targets": 14,
        "containers": True, "throttling": False, "kube_state": False,
    }  # fmt: skip

    def refuse(*_: Any) -> PromSource:
        raise MetricsError("The endpoint refused the sign-in")

    monkeypatch.setattr(service, "build", refuse)
    failed = client.post("/api/v1/metrics/source/test", params={"cluster_id": CLUSTER}, json=SOURCE)
    assert (
        failed.json()["ok"] is False
        and failed.json()["detail"] == "The endpoint refused the sign-in"
    )


def test_a_month_of_usage_history_is_thinned_and_keeps_its_shape() -> None:
    points = [
        UsagePoint(
            at=NOW + timedelta(minutes=10 * i), cpu=float(i % 100), memory=50.0, pods_running=i
        )
        for i in range(4320)
    ]
    thinned = thin(points, 720)
    assert len(thinned) == 720 and thinned[0].memory == 50.0
    assert thinned[-1].at == points[-1].at
    assert thin(points[:10], 720) == points[:10]
