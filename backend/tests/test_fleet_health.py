"""One health vocabulary: workloads are counted the same way for every screen."""

from datetime import UTC, datetime
from typing import Any

import pytest
from fastapi.testclient import TestClient

from kubeiq.api.v1 import fleet
from kubeiq.collectors.models import EvidenceBundle, Scope, ServiceSnapshot, WorkloadSnapshot
from kubeiq.detectors.correlate import correlate
from kubeiq.detectors.registry import run_detectors
from kubeiq.health import service
from kubeiq.health.models import WorkloadHealth
from kubeiq.products.map.builder import build_map
from tests.test_detectors import container, pod
from tests.test_settings import KUBECONFIG


def deployment(name: str, ready: int = 1) -> WorkloadSnapshot:
    return WorkloadSnapshot(
        ref=f"Deployment/shop/{name}",
        kind="Deployment",
        name=name,
        namespace="shop",
        desired=1,
        ready=ready,
        available=ready,
        updated=1,
        selector={"app": name},
    )


def sample() -> EvidenceBundle:
    crashing = pod(
        name="payment-7f9c-abcde",
        app="payment",
        containers=[container(state="waiting", reason="CrashLoopBackOff", restart_count=4)],
    )
    fine = pod(
        name="checkout-5d8f-fghij",
        app="checkout",
        owner="ReplicaSet/checkout-5d8f",
        labels={"app": "checkout", "pod-template-hash": "5d8f"},
        unhealthy=False,
        containers=[container(ready=True, state="running")],
    )
    job = pod(
        name="db-migrate-x",
        owner="Job/db-migrate",
        labels={},
        phase="Failed",
        containers=[container(state="terminated", reason="Error", exit_code=3)],
    )
    typo = ServiceSnapshot(
        ref="Service/shop/checkout",
        name="checkout",
        namespace="shop",
        type="ClusterIP",
        selector={"app": "checkut"},
        endpoints_ready=0,
    )
    return EvidenceBundle(
        scope=Scope(cluster_id="c1", namespace="shop"),
        collected_at=datetime(2026, 10, 30, 12, tzinfo=UTC),
        pods=[crashing, fine, job],
        workloads=[deployment("payment", ready=0), deployment("checkout"), deployment("idle")],
        services=[typo],
    )


def test_workloads_are_counted_once_each_with_what_is_actually_broken() -> None:
    bundle = sample()
    health = service.summarize(bundle, correlate(run_detectors(bundle)))
    assert (health.total, health.failing, health.degraded, health.healthy) == (4, 3, 0, 1)
    by_name = {w.name: w for w in health.unhealthy}
    assert set(by_name) == {"payment", "checkout", "db-migrate"}
    assert by_name["payment"].broken is None and by_name["payment"].problem == "CrashLoopBackOff"
    # The Deployment runs; the Service in front of it is what is broken.
    assert by_name["checkout"].broken == "Service/shop/checkout"
    assert by_name["db-migrate"].kind == "Job"


def test_the_map_reports_the_same_workload_counts() -> None:
    bundle = sample()
    incidents = correlate(run_detectors(bundle))
    health = service.summarize(bundle, incidents)
    on_map = build_map(bundle, [], [], incidents).workloads
    assert on_map is not None
    assert (on_map.total, on_map.failing, on_map.degraded) == (
        health.total,
        health.failing,
        health.degraded,
    )


def test_a_healthy_scope_says_so() -> None:
    bundle = EvidenceBundle(
        scope=Scope(cluster_id="c1", namespace="shop"),
        collected_at=datetime.now(UTC),
        workloads=[deployment("idle")],
    )
    health = service.summarize(bundle, [])
    assert (health.total, health.failing, health.degraded, health.healthy) == (1, 0, 0, 1)


def test_members_get_only_their_namespaces_merged(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    client.post("/api/v1/settings/kubeconfigs", json={"name": "staging", "content": KUBECONFIG})
    cluster = "upload:staging/staging"
    user = client.post("/api/v1/users", json={"username": "viewer", "password": "viewer-pass"})
    client.post(
        "/api/v1/projects",
        json={
            "name": "Shop",
            "scopes": [{"cluster_id": cluster, "namespaces": ["shop", "billing"]}],
            "members": [{"user_id": user.json()["id"], "role": "viewer"}],
        },
    )
    asked: list[str | None] = []

    async def fake(api: Any, scope: Scope, fresh: bool = False) -> WorkloadHealth:
        asked.append(scope.namespace)
        return WorkloadHealth(
            cluster_id=scope.cluster_id,
            namespace=scope.namespace,
            total=3,
            failing=1,
            healthy=2,
            checked_at=datetime.now(UTC),
        )

    monkeypatch.setattr(fleet.service, "workload_health", fake)
    viewer = TestClient(client.app)
    viewer.post("/api/v1/auth/login", json={"username": "viewer", "password": "viewer-pass"})

    merged = viewer.get("/api/v1/fleet/health", params={"cluster_id": cluster}).json()
    assert sorted(asked) == ["billing", "shop"]
    assert (merged["total"], merged["failing"]) == (6, 2)
    other = viewer.get(
        "/api/v1/fleet/health", params={"cluster_id": cluster, "namespace": "kube-system"}
    )
    assert other.status_code == 403
    asked.clear()
    assert client.get("/api/v1/fleet/health", params={"cluster_id": cluster}).json()["total"] == 3
    assert asked == [None]  # an admin gets the whole cluster in one look
