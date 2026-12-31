"""A small cluster for Cluster Cost's tests: two priced nodes, a shop and a lab."""

from typing import Any

import pytest

from kubeiq.core import k8s
from kubeiq.products.cost import collect, prices, service
from kubeiq.products.cost.prices import PriceTable
from tests.fake_api import FakeApi

GI = 2**30
TABLE = PriceTable(
    updated="2026-12-01",
    instances={"aws": {"eu-west-1": {"m5.xlarge": 0.214, "g5.xlarge": 1.123}}},
)


def node(
    name: str,
    instance: str | None = "m5.xlarge",
    cpu: str = "4",
    memory: str = "16Gi",
    region: str = "eu-west-1",
    provider: str = "aws:///eu-west-1a/i-0abc",
    labels: dict[str, str] | None = None,
    **capacity: str,
) -> dict[str, Any]:
    found = dict(labels or {})
    if instance:
        found["node.kubernetes.io/instance-type"] = instance
        found["topology.kubernetes.io/region"] = region
    return {
        "metadata": {"name": name, "labels": found, "creationTimestamp": "2026-11-01T00:00:00Z"},
        "spec": {"providerID": provider} if provider else {},
        "status": {"capacity": {"cpu": cpu, "memory": memory, **capacity}},
    }


def container(
    name: str = "app",
    cpu: str | None = "500m",
    memory: str | None = "1Gi",
    limits: dict[str, str] | None = None,
    **more: Any,
) -> dict[str, Any]:
    requests = {k: v for k, v in (("cpu", cpu), ("memory", memory)) if v}
    resources: dict[str, Any] = {"requests": requests} if requests else {}
    if limits:
        resources["limits"] = limits
    return {"name": name, "resources": resources, **more}


def pod(
    name: str,
    namespace: str = "shop",
    on: str | None = "node-a",
    owner: tuple[str, str] | None = ("ReplicaSet", "web-5d9"),
    containers: list[dict[str, Any]] | None = None,
    labels: dict[str, str] | None = None,
    phase: str = "Running",
    claims: tuple[str, ...] = (),
    statuses: list[dict[str, Any]] | None = None,
    created: str = "2026-12-01T00:00:00Z",
    ready: bool = True,
) -> dict[str, Any]:
    meta: dict[str, Any] = {
        "name": name,
        "namespace": namespace,
        "labels": labels or {},
        "creationTimestamp": created,
    }
    if owner:
        meta["ownerReferences"] = [{"kind": owner[0], "name": owner[1], "controller": True}]
    spec: dict[str, Any] = {"containers": containers or [container()]}
    if on:
        spec["nodeName"] = on
    if claims:
        spec["volumes"] = [{"name": c, "persistentVolumeClaim": {"claimName": c}} for c in claims]
    status: dict[str, Any] = {
        "phase": phase,
        "conditions": [{"type": "Ready", "status": "True" if ready else "False"}],
    }
    if statuses:
        status["containerStatuses"] = statuses
    return {"metadata": meta, "spec": spec, "status": status}


def replica_set(name: str, deployment: str, namespace: str = "shop") -> dict[str, Any]:
    owner = {"kind": "Deployment", "name": deployment, "controller": True}
    return {"metadata": {"name": name, "namespace": namespace, "ownerReferences": [owner]}}


def claim(
    name: str,
    namespace: str = "shop",
    size: str = "100Gi",
    storage_class: str = "gp3",
    volume: str | None = None,
) -> dict[str, Any]:
    return {
        "metadata": {
            "name": name,
            "namespace": namespace,
            "creationTimestamp": "2026-10-01T00:00:00Z",
        },
        "spec": {
            "storageClassName": storage_class,
            "volumeName": volume or f"pv-{name}",
            "resources": {"requests": {"storage": size}},
        },
        "status": {"phase": "Bound", "capacity": {"storage": size}},
    }


def usage(name: str, namespace: str = "shop", **containers: tuple[str, str]) -> dict[str, Any]:
    return {
        "metadata": {"name": name, "namespace": namespace},
        "containers": [
            {"name": c, "usage": {"cpu": cpu, "memory": memory}}
            for c, (cpu, memory) in containers.items()
        ],
    }


def balancer(name: str, namespace: str = "shop") -> dict[str, Any]:
    return {
        "metadata": {"name": name, "namespace": namespace},
        "spec": {"type": "LoadBalancer", "selector": {"app": name}},
    }


class Cluster(FakeApi):
    """Serves every list Cluster Cost asks for; what a test does not set is an empty list."""

    def __init__(self, metrics: bool = True) -> None:
        super().__init__()
        for path in collect.KINDS.values():
            self.serve(path, [])
        if metrics:
            self.serve(collect.POD_METRICS, [])

    def put(self, kind: str, *items: dict[str, Any]) -> "Cluster":
        self.serve(collect.KINDS[kind], list(items))
        return self

    def measured(self, *items: dict[str, Any]) -> "Cluster":
        self.serve(collect.POD_METRICS, list(items))
        return self


def shop(metrics: bool = True) -> Cluster:
    """node-a holds web (2 pods) and a lab job; node-b holds only the database. In money, at list
    price: each node costs $0.214 an hour."""
    cluster = Cluster(metrics)
    cluster.put("nodes", node("node-a"), node("node-b"))
    cluster.put("replicasets", replica_set("web-5d9", "web"))
    cluster.put(
        "pods",
        pod("web-1", labels={"team": "store"}),
        pod("web-2", labels={"team": "store"}),
        pod(
            "db-0",
            on="node-b",
            owner=("StatefulSet", "db"),
            claims=("data-db-0",),
            containers=[container("postgres", "1", "4Gi")],
            labels={"team": "data"},
        ),
        pod("train", "lab", owner=None, containers=[container("job", "250m", "512Mi")]),
        pod("done", "lab", owner=None, phase="Succeeded"),
    )
    cluster.put("persistentvolumeclaims", claim("data-db-0"))
    cluster.put("services", balancer("web"))
    if metrics:
        cluster.measured(
            usage("web-1", app=("100m", "256Mi")),
            usage("web-2", app=("120m", "300Mi")),
            usage("db-0", postgres=("400m", "3Gi")),
            usage("train", "lab", job=("10m", "64Mi")),
        )
    return cluster


@pytest.fixture
def cost_cluster(monkeypatch: pytest.MonkeyPatch) -> Cluster:
    """The shop, answering every read Cluster Cost makes, with the test price table."""
    cluster = shop()
    use(monkeypatch, cluster)
    return cluster


def use(monkeypatch: pytest.MonkeyPatch, cluster: FakeApi) -> None:
    monkeypatch.setattr(k8s, "get_json", cluster.get_json)
    monkeypatch.setattr(prices, "shipped", lambda: TABLE)
    prices.forget_cache()
    service.forget_cache()


def read(cluster: FakeApi) -> collect.Snapshot:
    """The cluster as Cluster Cost reads it, without an app."""
    original = k8s.get_json
    k8s.get_json = cluster.get_json  # type: ignore[assignment]
    try:
        return collect.snapshot(None)  # type: ignore[arg-type]
    finally:
        k8s.get_json = original
