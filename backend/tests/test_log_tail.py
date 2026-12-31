"""Aggregated log tailing: one ordered stream, bounded, in step with the pods that exist."""

import asyncio
import json
import queue
import time
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient
from kubernetes.client.exceptions import ApiException

from kubeiq.products.manager import tail
from tests.test_settings import KUBECONFIG

CLUSTER = "upload:staging/staging"


class FakeLog:
    """An open log response: ``write`` adds text, ``end`` closes it as the kubelet does."""

    def __init__(self) -> None:
        self.chunks: queue.Queue[bytes | None] = queue.Queue()
        self.closed = False
        self.released = False

    def write(self, text: str) -> None:
        self.chunks.put(text.encode())

    def end(self) -> None:
        self.chunks.put(None)

    def stream(self, _size: int, decode_content: bool = True) -> Iterator[bytes]:
        while True:
            chunk = self.chunks.get()
            if chunk is None or self.closed:
                return
            yield chunk

    def close(self) -> None:
        self.closed = True
        self.chunks.put(None)

    def release_conn(self) -> None:
        self.released = True


def running(name: str, containers: tuple[str, ...] = ("app",), uid: str = "") -> dict[str, Any]:
    return {
        "metadata": {"name": name, "uid": uid or f"uid-{name}"},
        "status": {
            "phase": "Running",
            "containerStatuses": [{"name": c, "state": {"running": {}}} for c in containers],
        },
    }


class Cluster:
    """Pods behind a Deployment's selector, and a log per container."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.pods: list[dict[str, Any]] = []
        self.logs: dict[tuple[str, str], list[FakeLog]] = {}
        self.queries: list[dict[str, Any]] = []
        self.selectors: list[str] = []
        self.refuse_logs = False
        monkeypatch.setattr(tail, "request", self.request)
        monkeypatch.setattr(tail, "open_stream", self.open_stream)
        monkeypatch.setattr(tail, "TICK_SECONDS", 0.01)
        monkeypatch.setattr(tail, "RECONCILE_SECONDS", 0.05)
        monkeypatch.setattr(tail, "FIRST_LINES_SECONDS", 0.1)
        monkeypatch.setattr(tail, "_sessions", {})

    def request(self, _api: Any, _method: str, path: str, *, query: Any = None, **_: Any) -> Any:
        if path.endswith("/deployments/web"):
            return {"spec": {"selector": {"matchLabels": {"app": "web"}}}}
        self.selectors.append(dict(query)["labelSelector"])
        return {"items": [dict(p) for p in self.pods], "metadata": {}}

    def open_stream(self, _api: Any, path: str, *, query: Any = None, **_: Any) -> FakeLog:
        if self.refuse_logs:
            raise ApiException(status=400, reason="container is waiting to start")
        asked = dict(query)
        pod = path.split("/")[-2]
        self.queries.append({"pod": pod, **asked})
        log = FakeLog()
        self.logs.setdefault((pod, asked["container"]), []).append(log)
        return log

    def log(self, pod: str, container: str = "app") -> FakeLog:
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline:
            if self.logs.get((pod, container)):
                return self.logs[(pod, container)][-1]
            time.sleep(0.005)
        raise AssertionError(f"No log was opened for {pod}/{container}")


@pytest.fixture
def cluster(monkeypatch: pytest.MonkeyPatch) -> Cluster:
    return Cluster(monkeypatch)


WEB = tail.Target(namespace="shop", group="apps", resource="deployments", name="web")


class View:
    """Runs ``tail.follow`` and collects its events until told to stop."""

    def __init__(self, target: tail.Target = WEB, lines: int = 50, user: str = "u1") -> None:
        self.gone = False
        self.may = True  # whether the reader may still read; asked again while the view is open
        self.events: list[tuple[str, dict[str, Any]]] = []
        self.target, self.lines, self.user = target, lines, user
        self.task: asyncio.Task[None] | None = None

    async def _gone(self) -> bool:
        return self.gone

    async def _may(self) -> bool:
        return self.may

    async def _read(self) -> None:
        stream = tail.follow(None, self.target, self.lines, self.user, self._gone, self._may)  # type: ignore[arg-type]
        async for event in stream:
            self.events.append((event["event"], json.loads(event["data"])))

    async def until(self, done: Any, seconds: float = 3.0) -> None:
        """Wait until ``done(self)`` is true of the events read so far."""
        if self.task is None:
            self.task = asyncio.create_task(self._read())
        deadline = time.monotonic() + seconds
        while not (self.events and done(self)):
            assert time.monotonic() < deadline, f"Timed out; events: {self.events}"
            await asyncio.sleep(0.005)

    async def close(self) -> None:
        self.gone = True
        if self.task is not None:
            await asyncio.wait_for(self.task, 3)

    @property
    def text(self) -> list[str]:
        return [
            line["m"] for kind, data in self.events if kind == "lines" for line in data["lines"]
        ]

    @property
    def lines_(self) -> list[dict[str, str]]:
        return [line for kind, data in self.events if kind == "lines" for line in data["lines"]]

    @property
    def pods(self) -> dict[str, Any]:
        return [data for kind, data in self.events if kind == "pods"][-1]


def stamp(second: int, fraction: str = "") -> str:
    return f"2026-01-02T03:04:{second:02d}{'.' + fraction if fraction else ''}Z"


def test_a_timestamp_sorts_by_time_not_by_text() -> None:
    # Kubernetes drops trailing zeros: ".1Z" is after ".12Z" as text, before it in time.
    short, long = tail.stamp_key(stamp(5, "1")), tail.stamp_key(stamp(5, "12"))
    assert short is not None and long is not None and short < long
    assert tail.stamp_key("2026-01-02T05:04:05+02:00") == tail.stamp_key("2026-01-02T03:04:05Z")
    assert tail.stamp_key("ERROR") is None


async def test_the_pods_of_a_workload_come_as_one_stream_in_time_order(cluster: Cluster) -> None:
    cluster.pods = [running("web-a"), running("web-b")]
    view = View()
    await view.until(lambda v: any(kind == "pods" for kind, _ in v.events))
    assert cluster.selectors == ["app=web"]
    cluster.log("web-a").write(f"{stamp(1)} a1\n{stamp(3)} a3\n{stamp(5)} a5\n")
    cluster.log("web-b").write(f"{stamp(2)} b2\n{stamp(4)} b4\n{stamp(6, '5')} b6\n")
    await view.until(lambda v: len(v.text) == 6)
    assert view.text == ["a1", "b2", "a3", "b4", "a5", "b6"]
    assert [(line["p"], line["c"]) for line in view.lines_][:2] == [
        ("web-a", "app"),
        ("web-b", "app"),
    ]
    assert view.lines_[5]["t"] == stamp(6, "5")
    assert {q["tailLines"] for q in cluster.queries} == {50}
    assert all(q["follow"] == "true" and q["timestamps"] == "true" for q in cluster.queries)
    assert view.pods["followed"] == 2 and view.pods["total"] == 2
    await view.close()


async def test_a_rollout_adds_the_new_pods_and_drops_the_old_ones(cluster: Cluster) -> None:
    cluster.pods = [running("web-old")]
    view = View()
    await view.until(lambda v: any(kind == "pods" for kind, _ in v.events))
    old = cluster.log("web-old")
    old.write(f"{stamp(1)} from the old pod\n")
    await view.until(lambda v: v.text == ["from the old pod"])

    cluster.pods = [running("web-new")]
    await view.until(lambda v: [p["name"] for p in v.pods["pods"]] == ["web-new"])
    assert old.closed and old.released
    cluster.log("web-new").write(f"{stamp(9)} from the new pod\n")
    await view.until(lambda v: v.text[-1] == "from the new pod")
    # A pod that joins later is read from its start, not only from now on.
    assert cluster.queries[-1]["tailLines"] == tail.MAX_TAIL
    await view.close()


async def test_a_container_that_restarts_is_read_again_without_repeats(cluster: Cluster) -> None:
    cluster.pods = [running("web-a")]
    view = View()
    await view.until(lambda v: any(kind == "pods" for kind, _ in v.events))
    first = cluster.log("web-a")
    first.write(f"{stamp(1)} one\n{stamp(2, '5')} two\n")
    await view.until(lambda v: len(v.text) == 2)
    first.end()  # the container restarted: the kubelet ends the stream

    deadline = time.monotonic() + 2
    while len(cluster.logs[("web-a", "app")]) < 2:
        await asyncio.sleep(0.01)
        assert time.monotonic() < deadline
    again = cluster.log("web-a")
    assert cluster.queries[-1]["sinceTime"] == stamp(2)  # whole seconds, as Kubernetes filters
    again.write(f"{stamp(2, '5')} two\n{stamp(3)} three\n")
    await view.until(lambda v: len(v.text) == 3)
    assert view.text == ["one", "two", "three"]
    await view.close()


async def test_a_container_that_finished_is_read_once(cluster: Cluster) -> None:
    done = running("job-x")
    done["status"]["containerStatuses"][0]["state"] = {"terminated": {"exitCode": 0}}
    cluster.pods = [done]
    view = View()
    await view.until(lambda v: any(kind == "pods" for kind, _ in v.events))
    log = cluster.log("job-x")
    log.write(f"{stamp(1)} all done\n")
    log.end()
    await view.until(lambda v: v.text == ["all done"])
    await asyncio.sleep(0.3)  # several rounds of listing the pods
    assert len(cluster.logs[("job-x", "app")]) == 1
    await view.close()


async def test_more_pods_than_the_limit_are_counted_honestly(
    cluster: Cluster, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(tail, "MAX_PODS", 3)
    cluster.pods = [running(f"web-{i}") for i in range(5)]
    view = View()
    await view.until(lambda v: any(kind == "pods" for kind, _ in v.events))
    assert (view.pods["followed"], view.pods["total"], view.pods["limit"]) == (3, 5, 3)
    assert [p["name"] for p in view.pods["pods"] if p["following"]] == ["web-0", "web-1", "web-2"]
    assert len(cluster.queries) == 3

    # The pods already followed stay when another one sorts before them.
    cluster.pods = [running("web-"), *cluster.pods]
    await view.until(lambda v: v.pods["total"] == 6)
    assert [p["name"] for p in view.pods["pods"] if p["following"]] == ["web-0", "web-1", "web-2"]
    await view.close()


async def test_a_noisy_pod_loses_its_oldest_lines_and_starves_nobody(
    cluster: Cluster, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(tail, "BUFFER_LINES", 20)
    monkeypatch.setattr(tail, "TICK_SECONDS", 0.2)
    cluster.pods = [running("web-loud"), running("web-quiet")]
    view = View()
    await view.until(lambda v: any(kind == "pods" for kind, _ in v.events))
    loud, quiet = cluster.log("web-loud"), cluster.log("web-quiet")
    loud.write("".join(f"{stamp(1, f'{i:04d}')} noise {i}\n" for i in range(1000)))
    quiet.write(f"{stamp(1, '5')} the quiet pod\n")
    await view.until(
        lambda v: "the quiet pod" in v.text and any(d.get("skipped") for _, d in v.events)
    )
    await view.until(lambda v: "noise 999" in v.text)
    lost = sum(s["lines"] for _, d in view.events for s in d.get("skipped", []))
    shown = [t for t in view.text if t.startswith("noise")]
    assert lost > 0 and lost + len(shown) == 1000
    assert shown[-1] == "noise 999"  # the newest lines are the ones kept
    await view.close()


def test_a_buffer_is_bounded_in_bytes_and_a_line_in_length(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(tail, "BUFFER_BYTES", 10_000)
    stream = tail.Stream(None, "shop", "web-a", "app", 10)  # type: ignore[arg-type]
    for i in range(100):
        stream._add(f"{stamp(1, f'{i:03d}')} " + "x" * 9_000, None)
    lines, skipped = stream.take()
    assert len(lines) == 2 and skipped == 98
    assert all(len(line.text) <= tail.MAX_LINE + 2 for line in lines)


def test_an_endless_line_is_cut_and_the_next_line_still_arrives() -> None:
    log = FakeLog()
    for _ in range(20):
        log.write("y" * 4096)
    log.write("tail of the long line\nnext\n")
    log.end()
    got = list(tail.split_lines(log, limit=10_000))
    assert [len(got[0]), got[1]] == [10_000, b"next"]


async def test_leaving_closes_every_stream_and_frees_the_place(cluster: Cluster) -> None:
    cluster.pods = [running("web-a", ("app", "sidecar")), running("web-b")]
    view = View()
    await view.until(lambda v: any(kind == "pods" for kind, _ in v.events))
    logs = [cluster.log("web-a"), cluster.log("web-a", "sidecar"), cluster.log("web-b")]
    assert tail._sessions == {"u1": 1}
    await view.close()
    assert tail._sessions == {}
    deadline = time.monotonic() + 2
    while not all(log.closed and log.released for log in logs):
        assert time.monotonic() < deadline
        await asyncio.sleep(0.01)


async def test_one_person_cannot_open_views_without_limit(
    cluster: Cluster, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(tail, "MAX_SESSIONS_EACH", 1)
    cluster.pods = [running("web-a")]
    first, second = View(), View()
    await first.until(lambda v: True)
    await second.until(lambda v: True)
    assert second.events == [("busy", {"limit": "yours", "most": 1})]
    await first.close()
    third = View()
    await third.until(lambda v: True)
    assert third.events[0][0] == "pods"
    await third.close()


async def test_a_few_people_cannot_take_every_place(
    cluster: Cluster, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert tail.MAX_SESSIONS_EACH * 4 < tail.MAX_SESSIONS
    monkeypatch.setattr(tail, "MAX_SESSIONS", 3)
    cluster.pods = [running("web-a")]
    views = [View(user="u1"), View(user="u1"), View(user="u1"), View(user="u2"), View(user="u3")]
    for view in views:
        await view.until(lambda v: True)
    assert views[2].events == [("busy", {"limit": "yours", "most": 2})]  # u1's third
    assert views[3].events[0][0] == "pods"
    assert views[4].events == [("busy", {"limit": "all", "most": 2})]  # no place left at all
    for view in views:
        await view.close()
    assert tail._sessions == {}


async def test_a_view_closes_when_its_reader_may_no_longer_read(
    cluster: Cluster, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(tail, "RECHECK_SECONDS", 0.05)
    cluster.pods = [running("web-a")]
    view = View()
    await view.until(lambda v: any(kind == "pods" for kind, _ in v.events))
    log = cluster.log("web-a")
    log.write(f"{stamp(1)} before\n")
    await view.until(lambda v: "before" in v.text)
    await asyncio.sleep(0.2)  # asked several times meanwhile, and still open
    assert view.task is not None and not view.task.done()

    view.may = False
    await asyncio.wait_for(view.task, 3)
    assert view.events[-1] == ("denied", {})
    assert tail._sessions == {}
    deadline = time.monotonic() + 2
    while not (log.closed and log.released):
        assert time.monotonic() < deadline
        await asyncio.sleep(0.01)


async def test_a_check_that_fails_closes_the_view(
    cluster: Cluster, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(tail, "RECHECK_SECONDS", 0.05)
    cluster.pods = [running("web-a")]
    view = View()

    async def broken() -> bool:
        raise RuntimeError("the database is away")

    view._may = broken  # type: ignore[method-assign]
    await view.until(lambda v: v.events[-1][0] == "denied")
    await view.close()
    assert tail._sessions == {}


async def test_a_selector_and_one_container(cluster: Cluster) -> None:
    cluster.pods = [running("api-1", ("app", "proxy"))]
    target = tail.Target(namespace="shop", selector="tier in (api, web),!canary", container="proxy")
    view = View(target)
    await view.until(lambda v: any(kind == "pods" for kind, _ in v.events))
    assert cluster.selectors == ["tier in (api, web),!canary"]
    assert view.pods["pods"][0]["containers"] == ["proxy"]
    assert [q["container"] for q in cluster.queries] == ["proxy"]
    await view.close()


async def test_a_pod_that_has_not_started_waits_and_then_joins(cluster: Cluster) -> None:
    waiting = running("web-a")
    waiting["status"] = {
        "phase": "Pending",
        "containerStatuses": [
            {"name": "app", "state": {"waiting": {"reason": "ContainerCreating"}}}
        ],
    }
    cluster.pods = [waiting]
    view = View()
    await view.until(lambda v: any(kind == "pods" for kind, _ in v.events))
    assert view.pods["pods"] == [
        {
            "name": "web-a",
            "status": "ContainerCreating",
            "containers": [],
            "following": False,
            "waiting": True,
        }
    ]
    assert cluster.queries == []
    cluster.pods = [running("web-a")]
    await view.until(lambda v: v.pods["followed"] == 1)
    await view.close()


async def test_a_kind_without_pods_says_so(cluster: Cluster) -> None:
    view = View(tail.Target(namespace="shop", group="", resource="configmaps", name="x"))
    await view.until(lambda v: True)
    assert "not available" in view.pods["error"]
    await view.close()


# The route: who may open it, and what it accepts.


def follow_params(**kw: Any) -> dict[str, Any]:
    base = {"cluster_id": CLUSTER, "namespace": "shop", "group": "apps", "version": "v1"}
    return base | {"resource": "deployments", "name": "web"} | kw


@pytest.fixture
def finite(monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    """The route with a stream that ends at once; what it was asked for is recorded."""
    asked: list[Any] = []

    async def fake(
        _api: Any, target: tail.Target, lines: int, user_id: str, _gone: Any, allowed: Any
    ) -> Any:
        asked.append((target, lines, user_id, allowed))
        yield {"event": "pods", "data": "{}"}

    monkeypatch.setattr(tail, "follow", fake)
    return asked


def test_the_route_needs_the_logs_permission_on_that_namespace(
    client: TestClient, finite: list[Any]
) -> None:
    client.post("/api/v1/settings/kubeconfigs", json={"name": "staging", "content": KUBECONFIG})
    user = client.post("/api/v1/users", json={"username": "vera", "password": "vera-pass-1"})
    client.post(
        "/api/v1/projects",
        json={
            "name": "Shop",
            "scopes": [{"cluster_id": CLUSTER, "namespaces": ["shop"]}],
            "members": [{"user_id": user.json()["id"], "role": "viewer"}],
        },
    )
    vera = TestClient(client.app)
    vera.post("/api/v1/auth/login", json={"username": "vera", "password": "vera-pass-1"})

    assert vera.get("/api/v1/manager/logs/follow", params=follow_params()).status_code == 200
    target, lines, _, allowed = finite[0]
    assert (target.namespace, target.resource, target.name, lines) == (
        "shop",
        "deployments",
        "web",
        50,
    )
    other = vera.get("/api/v1/manager/logs/follow", params=follow_params(namespace="bank"))
    assert other.status_code == 403
    assert len(finite) == 1

    # What the open view asks again: the same permission, as things are at that moment.
    assert asyncio.run(allowed()) is True
    [project] = client.get("/api/v1/projects").json()
    changed = {"name": "Shop", "scopes": [{"cluster_id": CLUSTER, "namespaces": ["bank"]}]}
    changed["members"] = [{"user_id": user.json()["id"], "role": "viewer"}]
    assert client.put(f"/api/v1/projects/{project['id']}", json=changed).status_code == 200
    assert asyncio.run(allowed()) is False


def test_an_open_view_ends_with_the_session(client: TestClient, finite: list[Any]) -> None:
    client.post("/api/v1/settings/kubeconfigs", json={"name": "staging", "content": KUBECONFIG})
    client.post(
        "/api/v1/users", json={"username": "omar", "password": "omar-pass-1", "role": "admin"}
    )
    omar = TestClient(client.app)
    omar.post("/api/v1/auth/login", json={"username": "omar", "password": "omar-pass-1"})
    assert omar.get("/api/v1/manager/logs/follow", params=follow_params()).status_code == 200
    allowed = finite[0][3]
    assert asyncio.run(allowed()) is True
    assert omar.post("/api/v1/auth/logout").status_code == 204
    assert asyncio.run(allowed()) is False


@pytest.mark.parametrize(
    "bad",
    [
        {"selector": "app=web;rm -rf"},
        {"selector": "app=web\n"},
        {"resource": "configmaps"},
        {"name": ""},
        {"name": "../../kube-system/pods"},
        {"namespace": "Shop/.."},
        {"lines": 100_000},
    ],
)
def test_the_route_refuses_what_is_not_a_workload_or_a_selector(
    client: TestClient, finite: list[Any], bad: dict[str, Any]
) -> None:
    client.post("/api/v1/settings/kubeconfigs", json={"name": "staging", "content": KUBECONFIG})
    response = client.get("/api/v1/manager/logs/follow", params=follow_params(**bad))
    assert response.status_code == 422, response.text
    assert finite == []


def test_the_route_takes_a_selector_in_place_of_a_workload(
    client: TestClient, finite: list[Any]
) -> None:
    client.post("/api/v1/settings/kubeconfigs", json={"name": "staging", "content": KUBECONFIG})
    params = {"cluster_id": CLUSTER, "namespace": "shop", "selector": "app=web,tier!=db"}
    assert client.get("/api/v1/manager/logs/follow", params=params).status_code == 200
    assert finite[0][0].selector == "app=web,tier!=db"
