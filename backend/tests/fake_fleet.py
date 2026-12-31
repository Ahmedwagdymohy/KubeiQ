"""Several clusters at once, each a table of objects, for code that reads with ``kube.request``.

``install`` answers the requests of ``fleet.search``, ``fleet.inventory`` and ``fleet.compare`` by
the address of the client that asks. A Secret keeps a value here so that a test fails the moment
anything asks for one in full.
"""

import re
import time
from typing import Any

import pytest
from kubernetes.client.exceptions import ApiException
from urllib3.exceptions import ReadTimeoutError

from kubeiq.fleet import compare, inventory, search

_PATH = re.compile(
    r"^/(?:api/v1|apis/(?P<group>[^/]+)/[^/]+)"
    r"(?:/namespaces/(?P<namespace>[^/]+))?/(?P<resource>[^/]+)(?:/(?P<name>[^/]+))?$"
)
_COLUMNS = {
    "nodes": ["Name", "Status", "Roles", "Age", "Version"],
    "deployments": ["Name", "Ready", "Up-to-date", "Available", "Age", "Containers", "Images"],
    "daemonsets": ["Name", "Desired", "Current", "Ready", "Age", "Containers", "Images"],
    "statefulsets": ["Name", "Ready", "Age", "Containers", "Images"],
}


def obj(name: str, namespace: str | None = "shop", **more: Any) -> dict[str, Any]:
    meta = {"name": name, "creationTimestamp": "2026-12-01T10:00:00Z", "uid": f"uid-{name}"}
    if namespace:
        meta["namespace"] = namespace
    meta.update(more.pop("metadata", {}))
    return {"metadata": meta, **more}


def workload(
    name: str,
    image: str = "registry.example/shop/web:1.4.2",
    namespace: str = "shop",
    replicas: int = 2,
    env: list[dict[str, Any]] | None = None,
    labels: dict[str, str] | None = None,
    **pod: Any,
) -> dict[str, Any]:
    container = {"name": "app", "image": image, "env": env or []}
    return obj(
        name,
        namespace,
        metadata={"labels": labels or {"app": name}, "managedFields": [{"manager": "kubectl"}]},
        spec={
            "replicas": replicas,
            "template": {
                "metadata": {"labels": {"app": name, "pod-template-hash": f"{name}-{replicas}"}},
                "spec": {"containers": [container], **pod},
            },
        },
        status={"readyReplicas": replicas, "observedGeneration": 7},
    )


def node(name: str, ready: bool = True, provider_id: str | None = None, **labels: str) -> Any:
    found = obj(name, None, metadata={"labels": labels}, spec={"providerID": provider_id})
    found["ready"] = ready
    return found


class FakeCluster:
    def __init__(self) -> None:
        self.objects: dict[str, list[dict[str, Any]]] = {}
        self.refused: set[str] = set()  # resources this cluster answers 403 for
        self.silent: set[str] = set()  # resources whose list never answers
        self.down: Exception | None = None
        self.delay = 0.0
        self.page = 0  # objects per answer; 0: all
        self.asked: list[tuple[str, str]] = []  # path, accept

    def add(self, resource: str, *objects: dict[str, Any]) -> None:
        self.objects.setdefault(resource, []).extend(objects)

    def answer(self, path: str, query: list[tuple[str, Any]], accept: str) -> Any:
        self.asked.append((path, accept))
        if self.delay:
            time.sleep(self.delay)
        if self.down:
            raise self.down
        found = _PATH.match(path)
        assert found, path
        resource, namespace, name = found["resource"], found["namespace"], found["name"]
        if resource in self.refused:
            raise ApiException(status=403, reason="Forbidden")
        if resource in self.silent:
            raise ReadTimeoutError(None, path, "Read timed out")  # type: ignore[arg-type]
        metadata = "PartialObjectMetadata" in accept
        assert resource != "secrets" or metadata, "a Secret was asked for in full"
        items = [
            o
            for o in self.objects.get(resource, [])
            if not namespace or o["metadata"].get("namespace") == namespace
        ]
        if name:
            assert not (resource == "configmaps" and name.startswith("sh.helm.release.v1."))
            match = [o for o in items if o["metadata"]["name"] == name]
            if not match:
                raise ApiException(status=404, reason="Not Found")
            return {"metadata": match[0]["metadata"]} if metadata else match[0]
        options = dict(query)
        for part in filter(None, str(options.get("labelSelector") or "").split(",")):
            items = [o for o in items if _selected(o["metadata"].get("labels") or {}, part)]
        limit = min(int(options.get("limit") or 0) or len(items), self.page or len(items))
        more = {"continue": "next"} if len(items) > limit else {}
        items = items[:limit]
        if "as=Table" in accept:
            return {**_table(resource, items), "metadata": more}
        if metadata:
            items = [{"metadata": o["metadata"]} for o in items]
        return {"items": items, "metadata": more}


def _selected(labels: dict[str, str], part: str) -> bool:
    if "!=" in part:
        key, value = part.split("!=", 1)
        return labels.get(key) != value
    if "=" in part:
        key, value = part.split("=", 1)
        return labels.get(key) == value
    return part in labels


def _table(resource: str, items: list[dict[str, Any]]) -> dict[str, Any]:
    columns = _COLUMNS[resource]
    rows = []
    for item in items:
        cells: list[Any] = [item["metadata"]["name"]] + [""] * (len(columns) - 1)
        if resource == "nodes":
            cells[1] = "Ready" if item.get("ready", True) else "NotReady"
        else:
            containers = item["spec"]["template"]["spec"]["containers"]
            cells[-1] = ",".join(c["image"] for c in containers)
        rows.append({"cells": cells, "object": {"metadata": item["metadata"]}})
    return {"columnDefinitions": [{"name": c} for c in columns], "rows": rows}


def install(monkeypatch: pytest.MonkeyPatch, clusters: dict[str, FakeCluster]) -> None:
    """``clusters``: API server address -> what is in it."""

    def request(api: Any, method: str, path: str, **more: Any) -> Any:
        assert method == "GET"  # nothing here may change a cluster
        cluster = clusters[api.configuration.host]
        return cluster.answer(path, more.get("query") or [], more.get("accept") or "")

    for module in (search, inventory, compare):
        monkeypatch.setattr(module, "request", request)
    search.forget()
    inventory.forget()
