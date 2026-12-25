"""What belongs to no namespace needs access to the whole cluster, whatever namespace a request
names: an editor of one namespace could drain nodes and apply cluster-wide objects by naming it."""

from collections.abc import Iterator
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient

from kubeiq.products.manager import actions, edit
from kubeiq.products.manager import api as manager_api
from kubeiq.products.manager.models import Action, Kind
from tests.test_auth import _sign_in

BINDING = """apiVersion: rbac.authorization.k8s.io/v1
kind: ClusterRoleBinding
metadata: {name: mine}
roleRef: {apiGroup: rbac.authorization.k8s.io, kind: ClusterRole, name: cluster-admin}
subjects: [{kind: ServiceAccount, name: default, namespace: shop}]
"""


@pytest.fixture
def changes(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> Iterator[list[str]]:
    """Changes are on. Returns what would have reached the cluster."""
    reached: list[str] = []
    kinds = [
        Kind(
            group="",
            version="v1",
            resource="configmaps",
            kind="ConfigMap",
            namespaced=True,
            label="",
            verbs=[],
        ),
        Kind(
            group="rbac.authorization.k8s.io",
            version="v1",
            resource="clusterrolebindings",
            kind="ClusterRoleBinding",
            namespaced=False,
            label="",
            verbs=[],
        ),
    ]

    async def discover(*_: Any) -> Any:
        return [SimpleNamespace(kinds=kinds)]

    def apply(_api: Any, kind: Any, _obj: Any, namespace: Any, *_: Any) -> Any:
        reached.append(f"apply {kind.resource}")
        return edit.ApplyResult(
            yaml="", object={}, name="mine", namespace=namespace, created=True, dry_run=False
        )

    def run(_api: Any, action: Action) -> str:
        reached.append(f"{action.action} {action.name}")
        return "done"

    monkeypatch.setattr(manager_api, "_client", lambda *_: None)
    monkeypatch.setattr(manager_api, "discover", discover)
    monkeypatch.setattr(edit, "apply", apply)
    monkeypatch.setattr(actions, "run", run)
    assert client.put("/api/v1/settings/changes", json={"enabled": True}).status_code == 200
    yield reached


def _editor(client: TestClient, name: str, namespaces: list[str]) -> TestClient:
    password = f"{name}-password"
    user = client.post("/api/v1/users", json={"username": name, "password": password}).json()
    project = {
        "name": f"Project {name}",
        "scopes": [{"cluster_id": "c1", "namespaces": namespaces}],
        "members": [{"user_id": user["id"], "role": "editor"}],
    }
    assert client.post("/api/v1/projects", json=project).status_code == 201
    return _sign_in(client, name, password)


@pytest.mark.parametrize("action", ["cordon", "uncordon", "drain"])
def test_a_namespace_editor_cannot_touch_nodes(
    client: TestClient, changes: list[str], action: str
) -> None:
    editor = _editor(client, "olga", ["shop"])
    body = {"cluster_id": "c1", "action": action, "resource": "nodes", "name": "n1"}
    for named in ({}, {"namespace": "shop"}):
        response = editor.post("/api/v1/manager/actions", json={"version": "v1"} | body | named)
        assert response.status_code == 403, response.text
    assert changes == []
    refused = client.get("/api/v1/audit").json()[0]
    assert refused["action"] == f"k8s.{action}" and refused["ok"] is False


@pytest.mark.parametrize("dry_run", [True, False])
def test_a_namespace_editor_cannot_apply_what_is_cluster_wide(
    client: TestClient, changes: list[str], dry_run: bool
) -> None:
    editor = _editor(client, "olga", ["shop"])
    in_yaml = BINDING.replace("{name: mine}", "{name: mine, namespace: shop}")
    for body in ({"yaml": BINDING}, {"yaml": BINDING, "namespace": "shop"}, {"yaml": in_yaml}):
        body = {"cluster_id": "c1", "dry_run": dry_run} | body
        response = editor.post("/api/v1/manager/apply", json=body)
        assert response.status_code == 403, response.text
    assert changes == []


def test_a_namespace_editor_still_applies_in_it(client: TestClient, changes: list[str]) -> None:
    editor = _editor(client, "olga", ["shop"])
    text = "apiVersion: v1\nkind: ConfigMap\nmetadata: {name: a, namespace: shop}\n"
    body = {"cluster_id": "c1", "dry_run": False, "yaml": text}
    assert editor.post("/api/v1/manager/apply", json=body).status_code == 200
    assert changes == ["apply configmaps"]


def test_an_editor_of_the_whole_cluster_still_may(client: TestClient, changes: list[str]) -> None:
    """Also when the page names the namespace it happens to show."""
    editor = _editor(client, "ed", [])
    body = {"cluster_id": "c1", "dry_run": False, "yaml": BINDING, "namespace": "shop"}
    assert editor.post("/api/v1/manager/apply", json=body).status_code == 200
    node = {"cluster_id": "c1", "version": "v1", "resource": "nodes", "name": "n1"}
    for action in ("cordon", "drain"):
        body = node | {"action": action, "namespace": "shop"}
        assert editor.post("/api/v1/manager/actions", json=body).status_code == 200
    assert changes == ["apply clusterrolebindings", "cordon n1", "drain n1"]
