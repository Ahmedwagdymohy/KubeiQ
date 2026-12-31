"""KubeiQ's own namespace holds its keys: nothing changes or opens it through KubeiQ."""

from collections.abc import Iterator
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient
from kubernetes.client import ApiClient
from kubernetes.client.exceptions import ApiException

from kubeiq.clusters import home, kube
from kubeiq.core import config
from kubeiq.products.manager import api as manager_api
from kubeiq.products.manager import edit
from kubeiq.products.manager.models import Kind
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

    def no_cluster(*_: Any) -> Any:  # nothing to wait for
        raise manager_api.shell.ShellError("no such pod")

    monkeypatch.setattr(manager_api.shell, "list_dir", no_cluster)
    elsewhere = client.get("/api/v1/manager/files", params={**files, "namespace": "shop"})
    assert not refused(elsewhere)


# --- A pod that reaches the node can read the home namespace from there ---------------------------


def _workload(kind: str, **pod: Any) -> dict[str, Any]:
    spec: dict[str, Any] = {"containers": [{"name": "a", "image": "x"}]} | pod
    if kind == "Pod":
        return {"kind": kind, "spec": spec}
    if kind == "CronJob":
        return {"kind": kind, "spec": {"jobTemplate": {"spec": {"template": {"spec": spec}}}}}
    return {"kind": kind, "spec": {"template": {"spec": spec}}}


def _container(**fields: Any) -> dict[str, Any]:
    return {"containers": [{"name": "a", "image": "x"} | fields]}


@pytest.mark.parametrize(
    ("pod", "what"),
    [
        ({"hostPID": True}, "hostPID"),
        ({"hostIPC": True}, "hostIPC"),
        ({"hostNetwork": True}, "hostNetwork"),
        ({"nodeName": "cp-1"}, "nodeName"),
        ({"volumes": [{"name": "h", "hostPath": {"path": "/"}}]}, "a hostPath volume"),
        ({"volumes": [{"name": "n", "nfs": {"server": "s", "path": "/"}}]}, "a nfs volume"),
        ({"volumes": [{"name": "c", "csi": {"driver": "d"}}]}, "a csi volume"),
        (
            {"securityContext": {"sysctls": [{"name": "kernel.shm_rmid_forced", "value": "1"}]}},
            "sysctls",
        ),
        (_container(securityContext={"privileged": True}), "privileged"),
        (
            _container(securityContext={"capabilities": {"add": ["SYS_ADMIN"]}}),
            "added capabilities",
        ),
        (_container(securityContext={"procMount": "Unmasked"}), "procMount"),
        (
            _container(securityContext={"seccompProfile": {"type": "Unconfined"}}),
            "seccompProfile Unconfined",
        ),
        (_container(ports=[{"containerPort": 80, "hostPort": 80}]), "hostPort"),
        (
            {"initContainers": [{"name": "i", "securityContext": {"privileged": True}}]},
            "privileged",
        ),
        (
            {"ephemeralContainers": [{"name": "d", "securityContext": {"privileged": True}}]},
            "privileged",
        ),
    ],
)
@pytest.mark.parametrize("kind", ["Pod", "Deployment", "DaemonSet", "Job", "CronJob", "Rollout"])
def test_what_reaches_a_node_is_found_in_every_pod_spec(
    kind: str, pod: dict[str, Any], what: str
) -> None:
    assert home.host_reach(_workload(kind, **pod)) == what


def test_an_ordinary_workload_reaches_no_node() -> None:
    ordinary = _workload(
        "Deployment",
        hostNetwork=False,
        securityContext={"runAsNonRoot": True, "seccompProfile": {"type": "RuntimeDefault"}},
        volumes=[
            {"name": "c", "configMap": {"name": "c"}},
            {"name": "d", "persistentVolumeClaim": {"claimName": "d"}},
            {"name": "t", "emptyDir": {}},
            {"name": "p", "projected": {"sources": []}},
        ],
        containers=[
            {
                "name": "a",
                "ports": [{"containerPort": 80}],
                "securityContext": {
                    "privileged": False,
                    "capabilities": {"drop": ["ALL"], "add": ["NET_BIND_SERVICE"]},
                },
            }
        ],
    )
    assert home.host_reach(ordinary) is None
    assert home.host_reach({"kind": "ConfigMap", "data": {"containers": "x"}}) is None
    volume = {"kind": "PersistentVolume", "spec": {"hostPath": {"path": "/"}}}
    assert home.host_reach(volume) == "a hostPath volume"
    assert home.host_reach({"kind": "List", "items": [volume]}) == "a hostPath volume"


HOST_POD = """\
apiVersion: v1
kind: Pod
metadata: {name: x, namespace: shop}
spec:
  containers: [{name: a, image: busybox}]
  volumes: [{name: h, hostPath: {path: /}}]
"""


@pytest.fixture
def applying(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> list[str | None]:
    """Changes are on, and the cluster is stood in for: what reaches it is recorded."""
    reached: list[str | None] = []
    kinds = [
        Kind(
            group="",
            version="v1",
            kind=kind,
            resource=resource,
            namespaced=True,
            label="",
            verbs=[],
        )
        for kind, resource in (("Pod", "pods"), ("ConfigMap", "configmaps"))
    ]

    async def discover(*_: Any) -> Any:
        return [SimpleNamespace(kinds=kinds)]

    def apply(api: Any, kind: Kind, obj: Any, namespace: str | None, *_: Any) -> edit.ApplyResult:
        reached.append(namespace)
        return edit.ApplyResult(
            yaml="", object={}, name="x", namespace=namespace, created=True, dry_run=False
        )

    monkeypatch.setattr(manager_api, "_client", lambda *_: None)
    monkeypatch.setattr(manager_api, "discover", discover)
    monkeypatch.setattr(edit, "apply", apply)
    client.post("/api/v1/settings/kubeconfigs", json={"name": "staging", "content": KUBECONFIG})
    client.put("/api/v1/settings/changes", json={"enabled": True})
    return reached


def test_a_pod_that_reaches_a_node_is_not_applied_where_kubeiq_runs(
    client: TestClient, in_a_pod: None, applying: list[str | None], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(home, "_lives_in", lambda api, namespace: True)
    body = {"cluster_id": CLUSTER, "yaml": HOST_POD, "dry_run": False}
    answer = client.post("/api/v1/manager/apply", json=body)
    assert answer.status_code == 403 and "a hostPath volume" in answer.json()["detail"]
    assert "KUBEIQ_ALLOW_HOST_PODS_ON_HOME_CLUSTER" in answer.json()["detail"]
    # An edit of an object that is already there is the same thing.
    assert client.post("/api/v1/manager/apply", json=body | {"existing": "x"}).status_code == 403
    assert applying == []
    event = client.get("/api/v1/audit").json()[0]
    assert event["ok"] is False and "access to a node" in event["detail"]

    plain = HOST_POD.split("  volumes:")[0]
    assert client.post("/api/v1/manager/apply", json=body | {"yaml": plain}).status_code == 200
    assert applying == ["shop"]

    # The person who installed KubeiQ may allow it.
    monkeypatch.setenv("KUBEIQ_ALLOW_HOST_PODS_ON_HOME_CLUSTER", "true")
    config.get_settings.cache_clear()
    assert client.post("/api/v1/manager/apply", json=body).status_code == 200
    config.get_settings.cache_clear()


def test_another_cluster_takes_such_a_pod(
    client: TestClient, in_a_pod: None, applying: list[str | None], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(home, "_lives_in", lambda api, namespace: False)
    body = {"cluster_id": CLUSTER, "yaml": HOST_POD, "dry_run": False}
    assert client.post("/api/v1/manager/apply", json=body).status_code == 200


def test_yaml_without_a_namespace_is_checked_where_it_lands(
    client: TestClient, applying: list[str | None], monkeypatch: pytest.MonkeyPatch
) -> None:
    """KubeiQ installed in "default": an object that names no namespace goes there."""
    monkeypatch.setenv("KUBEIQ_POD_NAMESPACE", "default")
    monkeypatch.setenv("KUBEIQ_POD_NAME", "kubeiq-0")
    home.forget()
    monkeypatch.setattr(home, "_lives_in", lambda api, namespace: True)
    text = "apiVersion: v1\nkind: ConfigMap\nmetadata: {name: a}\n"
    answer = client.post("/api/v1/manager/apply", json={"cluster_id": CLUSTER, "yaml": text})
    assert refused(answer) and applying == []
    home.forget()
