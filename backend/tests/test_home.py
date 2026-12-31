"""KubeiQ's own namespace holds its keys: nothing changes or opens it through KubeiQ."""

from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient
from kubernetes.client import ApiClient
from kubernetes.client.exceptions import ApiException

from kubeiq.clusters import home, kube
from tests.conftest import MASTER_KEY
from tests.test_api_tokens import sign_in
from tests.test_settings import KUBECONFIG

CLUSTER = "upload:staging/staging"
HOME = "kubeiq-system"


@pytest.fixture
def in_a_pod(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setenv("KUBEIQ_POD_NAMESPACE", HOME)
    monkeypatch.setenv("KUBEIQ_POD_NAME", "kubeiq-0")
    monkeypatch.setenv("KUBEIQ_POD_UID", "uid-of-this-pod")
    home.forget()
    yield
    home.forget()


class Registry:
    def __init__(self, api: Any = None) -> None:
        self.api, self.asked = api, 0

    def api_client(self, cluster_id: str) -> Any:
        self.asked += 1
        return self.api or ApiClient()


async def test_outside_a_cluster_there_is_no_home(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("KUBEIQ_POD_NAMESPACE", raising=False)
    monkeypatch.setattr(home, "_MOUNTED", home.Path("/nonexistent/namespace"))
    assert home.namespace() is None
    assert not await home.is_home(Registry(), "in-cluster:self", "kubeiq-system")  # type: ignore[arg-type]
    assert not home.names_home("namespaces/kubeiq-system")


async def test_the_cluster_kubeiq_runs_in_is_home_without_asking(in_a_pod: None) -> None:
    registry = Registry()
    assert await home.is_home(registry, "in-cluster:self", HOME)  # type: ignore[arg-type]
    assert not await home.is_home(registry, "in-cluster:self", "shop")  # type: ignore[arg-type]
    assert not await home.is_home(registry, "in-cluster:self", None)  # type: ignore[arg-type]
    assert registry.asked == 0
    assert home.names_home(f"namespaces/{HOME}") and home.names_home(f"Namespace/{HOME}")
    assert not home.names_home("namespaces/shop") and not home.names_home(f"pods/{HOME}")


@pytest.mark.parametrize(
    ("answer", "is_home"),
    [
        ({"metadata": {"uid": "uid-of-this-pod"}}, True),  # the same cluster, connected again
        ({"metadata": {"uid": "another-pod"}}, False),  # another cluster with the same names
        (ApiException(status=404), False),  # no such pod there
        (ApiException(status=403), True),  # cannot tell: refuse
        (TimeoutError(), True),
    ],
)
async def test_a_second_connection_to_the_same_cluster_is_recognised(
    in_a_pod: None, monkeypatch: pytest.MonkeyPatch, answer: Any, is_home: bool
) -> None:
    asked: list[str] = []

    def request(api: Any, method: str, path: str, **_: Any) -> Any:
        asked.append(path)
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(kube, "request", request)
    registry = Registry()
    assert await home.is_home(registry, CLUSTER, HOME) is is_home  # type: ignore[arg-type]
    assert asked == [f"/api/v1/namespaces/{HOME}/pods/kubeiq-0"]
    await home.is_home(registry, CLUSTER, HOME)  # type: ignore[arg-type]
    assert len(asked) == 1  # remembered for a while
    assert not await home.is_home(registry, CLUSTER, "shop")  # type: ignore[arg-type]


def refused(response: Any) -> bool:
    return response.status_code == 403 and "KubeiQ itself runs in" in response.json()["detail"]


def test_no_route_changes_or_opens_the_home_namespace_even_for_an_admin(
    client: TestClient, in_a_pod: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    client.post("/api/v1/settings/kubeconfigs", json={"name": "staging", "content": KUBECONFIG})
    client.put("/api/v1/settings/changes", json={"enabled": True})
    monkeypatch.setattr(home, "_lives_in", lambda api, namespace: True)
    scope = {"cluster_id": CLUSTER, "namespace": HOME}

    def act(action: str, group: str, resource: str, name: str, **more: Any) -> Any:
        body = {**scope, "action": action, "group": group, "version": "v1"}
        return client.post(
            "/api/v1/manager/actions", json={**body, "resource": resource, "name": name, **more}
        )

    assert refused(act("delete", "", "pods", "kubeiq-0"))
    assert refused(act("restart", "apps", "statefulsets", "kubeiq"))
    assert refused(act("scale", "apps", "statefulsets", "kubeiq", replicas=0))
    # The namespace itself, which is a cluster-wide object.
    assert refused(act("delete", "", "namespaces", HOME, namespace=None))

    pod = f"apiVersion: v1\nkind: Pod\nmetadata: {{name: x, namespace: {HOME}}}\nspec: {{}}\n"
    for dry_run in (True, False):
        applied = client.post(
            "/api/v1/manager/apply", json={"cluster_id": CLUSTER, "yaml": pod, "dry_run": dry_run}
        )
        assert refused(applied)
    files = {**scope, "pod": "kubeiq-0", "container": "backend", "path": "/data"}
    assert refused(client.get("/api/v1/manager/files", params=files))
    key = {**files, "path": "/data/.kubeiq-master-key"}
    assert refused(client.get("/api/v1/manager/files/download", params=key))

    browser = sign_in(client, "admin", MASTER_KEY)
    url = (
        f"/api/v1/manager/exec?cluster_id={CLUSTER}&namespace={HOME}&pod=kubeiq-0&container=backend"
    )
    with browser.websocket_connect(url, headers={"origin": "http://testserver"}) as ws:
        assert "KubeiQ itself runs in" in ws.receive_json()["message"]

    # Every attempt is in Activity, as refused.
    events = [
        e for e in client.get("/api/v1/audit").json() if "KubeiQ itself" in (e["detail"] or "")
    ]
    assert {e["action"] for e in events} >= {"k8s.delete", "k8s.exec", "k8s.files", "k8s.scale"}
    assert all(e["ok"] is False for e in events)

    # Another namespace of the same cluster is not held back by this rule.
    elsewhere = client.get("/api/v1/manager/files", params={**files, "namespace": "shop"})
    assert not refused(elsewhere)
