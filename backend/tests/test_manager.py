"""Cluster Manager: discovery, Secret safety, path validation and opt-in changes."""

import asyncio

import pytest
from fastapi.testclient import TestClient

from kubeiq.clusters.kube import InvalidPathError, resource_path
from kubeiq.products.manager import actions
from kubeiq.products.manager import watch as live
from kubeiq.products.manager.discovery import _kinds, categorize, label
from kubeiq.products.manager.models import Action
from kubeiq.products.manager.resources import clean
from tests.test_settings import KUBECONFIG

CORE = {
    "resources": [
        {"name": "pods", "kind": "Pod", "namespaced": True, "verbs": ["get", "list"]},
        {"name": "pods/log", "kind": "Pod", "namespaced": True, "verbs": ["get"]},
        {"name": "secrets", "kind": "Secret", "namespaced": True, "verbs": ["get", "list"]},
        {"name": "nodes", "kind": "Node", "namespaced": False, "verbs": ["get", "list"]},
        {"name": "endpoints", "kind": "Endpoints", "namespaced": True, "verbs": ["list"]},
        {"name": "bindings", "kind": "Binding", "namespaced": True, "verbs": ["create"]},
    ]
}
CRD = {
    "resources": [
        {"name": "certificates", "kind": "Certificate", "namespaced": True, "verbs": ["list"]},
        {"name": "orders", "kind": "Order", "namespaced": True, "verbs": ["list"]},
    ]
}


def test_discovery_groups_kinds_into_categories() -> None:
    kinds = _kinds("", "v1", CORE) + _kinds("cert-manager.io", "v1", CRD)
    assert [k.resource for k in kinds] == ["pods", "secrets", "nodes", "certificates", "orders"]
    categories = {c.name: [k.resource for k in c.kinds] for c in categorize(kinds)}
    assert categories == {
        "Workloads": ["pods"],
        "Network": ["certificates"],  # a kind KubeiQ has its own view for (ADR 0058)
        "Config": ["secrets"],
        "Cluster": ["nodes"],
        "Custom Resources": ["orders"],
    }


def test_labels_are_plural_and_spaced() -> None:
    assert label("PersistentVolumeClaim") == "Persistent Volume Claims"
    assert label("Ingress") == "Ingresses"
    assert label("NetworkPolicy") == "Network Policies"
    assert label("Gateway") == "Gateways"


def test_secret_values_and_applied_config_are_dropped() -> None:
    secret = {
        "metadata": {
            "name": "db",
            "managedFields": [{}],
            "annotations": {"kubectl.kubernetes.io/last-applied-configuration": "{password}"},
        },
        "data": {"password": "c2VjcmV0"},
        "stringData": {"token": "x"},
    }
    cleaned = clean(secret, secret=True)
    assert "data" not in cleaned and "stringData" not in cleaned
    assert cleaned["metadata"] == {"name": "db", "annotations": {}}


def test_paths_are_validated() -> None:
    assert resource_path("apps", "v1", "deployments", "shop", "web") == (
        "/apis/apps/v1/namespaces/shop/deployments/web"
    )
    assert resource_path("", "v1", "nodes") == "/api/v1/nodes"
    for bad in [("", "v1", "pods/../secrets"), ("a/b", "v1", "pods"), ("", "1", "pods")]:
        with pytest.raises(InvalidPathError):
            resource_path(*bad)
    with pytest.raises(InvalidPathError):
        resource_path("", "v1", "pods", "shop", "../x")


@pytest.mark.parametrize("segment", [".", "..", "...", "%2e%2e", "a/b", "", "x" * 254])
def test_dot_segments_never_reach_the_cluster(segment: str) -> None:
    """The HTTP client collapses "..", so one would leave the namespace a user is limited to."""
    if segment:  # an empty resource is invalid; an empty namespace or name means "none"
        for args in [("", "v1", "pods", segment), ("", "v1", "pods", "shop", segment)]:
            with pytest.raises(InvalidPathError):
                resource_path(*args)
    with pytest.raises(InvalidPathError):
        resource_path("", "v1", segment, "shop")
    with pytest.raises(InvalidPathError):
        resource_path(segment or "..", "v1", "pods", "shop")


def test_a_limited_user_cannot_list_or_delete_outside_the_namespace(client: TestClient) -> None:
    client.post("/api/v1/settings/kubeconfigs", json={"name": "staging", "content": KUBECONFIG})
    scope = {"cluster_id": "upload:staging/staging"}
    listed = client.get(
        "/api/v1/manager/list",
        params={**scope, "version": "v1", "resource": "..", "namespace": "shop"},
    )
    assert listed.status_code == 422
    one = client.get(
        "/api/v1/manager/object",
        params={**scope, "version": "v1", "resource": "pods", "namespace": "shop", "name": ".."},
    )
    assert one.status_code == 422
    client.put("/api/v1/settings/changes", json={"enabled": True})
    deleted = client.post(
        "/api/v1/manager/actions",
        json={
            **scope,
            "action": "delete",
            "version": "v1",
            "resource": "..",
            "namespace": "shop",
            "name": "..",
        },
    )
    assert deleted.status_code == 422
    assert "Invalid" in deleted.json()["detail"]


def test_actions_only_apply_to_fitting_kinds() -> None:
    base = {"cluster_id": "c", "version": "v1", "name": "x", "namespace": "shop"}
    with pytest.raises(actions.UnsupportedActionError):
        actions.validate(Action(action="scale", resource="pods", replicas=2, **base))
    with pytest.raises(actions.UnsupportedActionError):
        actions.validate(Action(action="scale", group="apps", resource="deployments", **base))
    with pytest.raises(actions.UnsupportedActionError):
        actions.validate(Action(action="cordon", resource="pods", **base))
    actions.validate(Action(action="restart", group="apps", resource="deployments", **base))


def test_changes_are_off_until_an_admin_turns_them_on(client: TestClient) -> None:
    client.post("/api/v1/settings/kubeconfigs", json={"name": "staging", "content": KUBECONFIG})
    body = {
        "cluster_id": "upload:staging/staging",
        "action": "restart",
        "group": "apps",
        "version": "v1",
        "resource": "deployments",
        "namespace": "shop",
        "name": "web",
    }
    off = client.post("/api/v1/manager/actions", json=body)
    assert off.status_code == 403
    assert "turned off" in off.json()["detail"]

    assert client.put("/api/v1/settings/changes", json={"enabled": True}).json()["enabled"]
    user = client.post("/api/v1/users", json={"username": "viewer", "password": "viewer-pass"})
    client.post(
        "/api/v1/projects",
        json={
            "name": "Shop",
            "scopes": [{"cluster_id": "upload:staging/staging", "namespaces": ["shop"]}],
            "members": [{"user_id": user.json()["id"], "role": "viewer"}],
        },
    )
    viewer = TestClient(client.app)
    viewer.post("/api/v1/auth/login", json={"username": "viewer", "password": "viewer-pass"})
    assert viewer.post("/api/v1/manager/actions", json=body).status_code == 403
    assert viewer.get("/api/v1/auth/me").json()["changes_enabled"] is True

    actions_logged = [e["action"] for e in client.get("/api/v1/audit").json()]
    assert "settings.changes" in actions_logged


def test_label_selector_from_workloads_and_services() -> None:
    from kubeiq.products.manager.resources import label_selector

    assert label_selector({"matchLabels": {"app": "payment"}}) == "app=payment"
    assert label_selector({"app": "web", "tier": "front"}) == "app=web,tier=front"  # Service
    assert (
        label_selector(
            {
                "matchLabels": {"app": "api"},
                "matchExpressions": [
                    {"key": "env", "operator": "In", "values": ["prod", "stage"]},
                    {"key": "canary", "operator": "DoesNotExist"},
                ],
            }
        )
        == "app=api,env in (prod,stage),!canary"
    )
    assert label_selector(None) == ""


def test_workload_pods_lists_selected_pods_problems_first(monkeypatch: pytest.MonkeyPatch) -> None:
    from typing import Any

    from kubeiq.products.manager import resources

    def pod(name: str, ready: bool, restarts: int, waiting: str | None = None) -> dict[str, Any]:
        state = {"waiting": {"reason": waiting}} if waiting else {"running": {}}
        return {
            "metadata": {"name": name},
            "spec": {"containers": [{"name": "app"}]},
            "status": {
                "phase": "Running",
                "containerStatuses": [{"ready": ready, "restartCount": restarts, "state": state}],
            },
        }

    calls: list[tuple[str, Any]] = []

    def fake_request(_api: object, _method: str, path: str, *, query: Any = None, **_: Any) -> Any:
        calls.append((path, query))
        if path.endswith("/deployments/payment"):
            return {"spec": {"selector": {"matchLabels": {"app": "payment"}}}}
        return {
            "items": [pod("payment-ok", True, 0), pod("payment-bad", False, 12, "CrashLoopBackOff")]
        }

    monkeypatch.setattr(resources, "request", fake_request)
    pods = resources.workload_pods(None, "apps", "v1", "deployments", "shop", "payment")  # type: ignore[arg-type]

    assert [(p.name, p.status, p.ready, p.restarts) for p in pods] == [
        ("payment-bad", "CrashLoopBackOff", "0/1", 12),
        ("payment-ok", "Running", "1/1", 0),
    ]
    assert calls[1] == (
        "/api/v1/namespaces/shop/pods",
        [("labelSelector", "app=payment"), ("limit", 100)],
    )
    assert resources.workload_pods(None, "", "v1", "configmaps", "shop", "x") == []  # type: ignore[arg-type]


def test_pods_endpoint_checks_access(client: TestClient) -> None:
    response = client.get(
        "/api/v1/manager/pods",
        params={
            "cluster_id": "kubeconfig:missing",
            "group": "apps",
            "version": "v1",
            "resource": "deployments",
            "namespace": "shop",
            "name": "payment",
        },
    )
    assert response.status_code == 404


def test_pods_of_a_service_need_no_group(client: TestClient) -> None:
    """Services are in the core group (""), which the frontend leaves out of the query."""
    response = client.get(
        "/api/v1/manager/pods",
        params={
            "cluster_id": "kubeconfig:missing",
            "version": "v1",
            "resource": "services",
            "namespace": "shop",
            "name": "payment",
        },
    )
    assert response.status_code == 404  # the cluster, not a 422 for the missing group


def test_logs_since_returns_only_the_lines_after_the_last_one_shown(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from typing import Any

    from kubeiq.products.manager import resources

    last = "2026-01-02T03:04:05.200000000Z"
    text = "\n".join(
        [
            "2026-01-02T03:04:05.100000000Z one",
            f"{last} two",
            "2026-01-02T03:04:05.300000000Z three",
            "2026-01-02T03:04:06.000000000Z four",
        ]
    )
    queries: list[Any] = []

    def fake_request(_api: object, _method: str, path: str, *, query: Any = None, **_: Any) -> Any:
        if path.endswith("/log"):
            queries.append(query)
            return text
        return {"spec": {"containers": [{"name": "app"}]}}

    monkeypatch.setattr(resources, "request", fake_request)
    logs = resources.pod_logs(None, "shop", "web-1", None, 500, False, last)  # type: ignore[arg-type]

    # Kubernetes filters by the whole second; the lines already shown are dropped here.
    assert ("sinceTime", "2026-01-02T03:04:05Z") in queries[0]
    assert [line.split(" ", 1)[1] for line in logs.lines] == ["three", "four"]

    full = resources.pod_logs(None, "shop", "web-1", None, 500, False)  # type: ignore[arg-type]
    assert len(full.lines) == 4
    assert all(key != "sinceTime" for key, _ in queries[1])


def test_logs_since_keeps_everything_when_the_last_line_is_gone() -> None:
    from kubeiq.products.manager.resources import lines_after

    lines = ["2026-01-02T03:04:07.000000000Z a", "2026-01-02T03:04:08.000000000Z b"]
    assert lines_after(lines, "2026-01-02T03:04:05.200000000Z") == lines
    assert lines_after([], "2026-01-02T03:04:05.200000000Z") == []


def test_logs_since_must_be_a_timestamp(client: TestClient) -> None:
    response = client.get(
        "/api/v1/manager/logs",
        params={"cluster_id": "x", "namespace": "shop", "pod": "web-1", "since": "yesterday"},
    )
    assert response.status_code == 422


async def test_a_kind_the_role_does_not_cover_says_to_apply_the_access_again() -> None:
    """A cluster connected before a kind was added to the role answers 403 for it."""
    from fastapi import HTTPException
    from kubernetes.client.exceptions import ApiException

    from kubeiq.products.manager import api

    def refuse() -> None:
        raise ApiException(status=403, reason="Forbidden")

    with pytest.raises(HTTPException) as refused:
        await api._call(refuse)
    assert refused.value.status_code == 502
    assert "apply the read-only access again" in refused.value.detail


# ---------- Live lists: a watch that stays open ----------


class _Watching:
    """One open ``/manager/watch`` stream, read in the background."""

    def __init__(self, user: str = "u1") -> None:
        self.may = True
        self.gone = False
        self.events: list[str] = []
        self.task = asyncio.create_task(self._read(user))

    async def _read(self, user: str) -> None:
        async def disconnected() -> bool:
            return self.gone

        async def allowed() -> bool:
            return self.may

        stream = live.changes(None, "", "v1", "pods", "shop", disconnected, user, allowed)  # type: ignore[arg-type]
        async for event in stream:
            self.events.append(event["event"])

    async def first(self) -> str:
        for _ in range(200):
            if self.events:
                return self.events[0]
            await asyncio.sleep(0.01)
        raise AssertionError("the watch said nothing")

    async def close(self) -> None:
        self.gone = True
        await asyncio.wait_for(self.task, 3)


@pytest.fixture
def quiet_watch(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(live, "_watch", lambda api, path, emit, stop: stop.wait(5))
    monkeypatch.setattr(live, "_open", {})
    monkeypatch.setattr(live, "RECHECK_SECONDS", 0.05)


async def test_a_live_list_closes_when_its_reader_may_no_longer_read(quiet_watch: None) -> None:
    watching = _Watching()
    assert await watching.first() == "ready"
    await asyncio.sleep(0.2)  # asked several times meanwhile, and still open
    assert not watching.task.done() and live._open == {"u1": 1}
    watching.may = False
    await asyncio.wait_for(watching.task, 3)
    assert watching.events == ["ready", "denied"]
    assert live._open == {}


async def test_live_lists_have_a_limit_for_one_person_and_for_everyone(
    quiet_watch: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert live.MAX_WATCHES_EACH * 4 < live.MAX_WATCHES
    monkeypatch.setattr(live, "MAX_WATCHES_EACH", 2)
    monkeypatch.setattr(live, "MAX_WATCHES", 3)
    open_ = [_Watching("u1"), _Watching("u1"), _Watching("u1"), _Watching("u2"), _Watching("u3")]
    said = [await watching.first() for watching in open_]
    assert said == ["ready", "ready", "busy", "ready", "busy"]
    await asyncio.wait_for(open_[2].task, 3)  # a refused watch ends by itself
    for watching in open_:
        await watching.close()
    assert live._open == {}
    again = _Watching("u1")
    assert await again.first() == "ready"
    await again.close()
