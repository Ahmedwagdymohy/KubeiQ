"""Cluster Manager's namespace overview: usage, quotas, default limits and who may see them."""

from typing import Any

import pytest
from fastapi.testclient import TestClient
from kubernetes.client.exceptions import ApiException

from kubeiq.products.manager import enrich, namespace
from tests.test_impact import CLUSTER, viewer  # noqa: F401 - a viewer of shop only

GI = 2**30


def pod(phase: str, *resources: dict[str, Any]) -> dict[str, Any]:
    return {
        "spec": {"containers": [{"name": "app", "resources": r} for r in resources]},
        "status": {"phase": phase},
    }


ANSWERS: dict[str, Any] = {
    "/api/v1/namespaces/shop": {"metadata": {"creationTimestamp": "2026-10-01T00:00:00Z"}},
    "/api/v1/namespaces/shop/pods": {
        "items": [
            pod(
                "Running",
                {"requests": {"cpu": "250m"}, "limits": {"cpu": "1", "memory": "1Gi"}},
                {},
            ),
            pod("Succeeded", {"requests": {"cpu": "8"}}),  # finished: holds nothing
        ]
    },
    "/api/v1/namespaces/shop/resourcequotas": {
        "items": [
            {
                "metadata": {"name": "team"},
                "status": {
                    "hard": {"requests.cpu": "2", "limits.memory": "4Gi", "pods": "10"},
                    "used": {"requests.cpu": "250m", "limits.memory": "1Gi", "pods": "1"},
                },
            }
        ]
    },
    "/api/v1/namespaces/shop/limitranges": {
        "items": [
            {
                "metadata": {"name": "defaults"},
                "spec": {
                    "limits": [
                        {
                            "type": "Container",
                            "default": {"memory": "256Mi"},
                            "defaultRequest": {"memory": "64Mi"},
                            "max": {"cpu": "2"},
                        }
                    ]
                },
            }
        ]
    },
    "/apis/metrics.k8s.io/v1beta1/namespaces/shop/pods": {
        "items": [
            {
                "metadata": {"name": "web", "namespace": "shop"},
                "containers": [{"usage": {"cpu": "100m", "memory": "512Mi"}}],
            }
        ]
    },
}


@pytest.fixture
def answers(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    known = dict(ANSWERS)

    def request(_: Any, method: str, path: str, **__: Any) -> Any:
        found = known.get(path, 404)
        if isinstance(found, int):
            raise ApiException(status=found, reason="no")
        return found

    monkeypatch.setattr(namespace, "request", request)
    monkeypatch.setattr(enrich, "request", request)
    return known


def test_usage_against_requests_and_limits(answers: dict[str, Any]) -> None:
    found = namespace.overview(None, "shop")  # type: ignore[arg-type]
    assert (found.pods, found.containers) == (1, 2)
    assert found.cpu == namespace.Measure(used=0.1, requested=0.25, limit=1, unlimited=1)
    # Only the limit is set: Kubernetes requests that much.
    assert found.memory == namespace.Measure(used=GI / 2, requested=GI, limit=GI, unlimited=1)
    assert found.metrics_error is None and found.unchecked == []


def test_quotas_and_default_limits(answers: dict[str, Any]) -> None:
    found = namespace.overview(None, "shop")  # type: ignore[arg-type]
    [quota] = found.quotas
    assert [(i.resource, i.used, i.hard, i.unit) for i in quota.items] == [
        ("limits.memory", GI, 4 * GI, "bytes"),
        ("pods", 1, 10, "count"),
        ("requests.cpu", 0.25, 2, "cores"),
    ]
    assert [(r.resource, r.default, r.default_request, r.max) for r in found.limits] == [
        ("cpu", None, None, "2"),
        ("memory", "256Mi", "64Mi", None),
    ]


@pytest.mark.parametrize(
    ("resource", "unit"),
    [
        ("cpu", "cores"),
        ("limits.cpu", "cores"),
        ("requests.ephemeral-storage", "bytes"),
        ("gold.storageclass.storage.k8s.io/requests.storage", "bytes"),
        ("gold.storageclass.storage.k8s.io/persistentvolumeclaims", "count"),
        ("count/deployments.apps", "count"),
        ("requests.nvidia.com/gpu", "count"),
    ],
)
def test_units(resource: str, unit: str) -> None:
    assert namespace.unit_of(resource) == unit


def test_missing_metrics_and_quota_access_are_said_not_guessed(answers: dict[str, Any]) -> None:
    del answers["/apis/metrics.k8s.io/v1beta1/namespaces/shop/pods"]
    answers["/api/v1/namespaces/shop"] = 403
    answers["/api/v1/namespaces/shop/resourcequotas"] = 403
    found = namespace.overview(None, "shop")  # type: ignore[arg-type]
    assert found.cpu.used is None and found.metrics_error == "Usage needs metrics-server"
    assert found.quotas == [] and found.unchecked == ["quotas"]


def test_the_api_checks_access(viewer: TestClient, answers: dict[str, Any]) -> None:  # noqa: F811
    url = "/api/v1/manager/namespace"
    seen = viewer.get(url, params={"cluster_id": CLUSTER, "namespace": "shop"})
    assert seen.status_code == 200 and seen.json()["pods"] == 1
    other = viewer.get(url, params={"cluster_id": CLUSTER, "namespace": "bank"})
    assert other.status_code == 403
    assert viewer.get(url, params={"cluster_id": CLUSTER}).status_code == 422
    assert viewer.get(url, params={"cluster_id": "x", "namespace": "shop"}).status_code == 403
    answers["/api/v1/namespaces/shop"] = 404
    gone = viewer.get(url, params={"cluster_id": CLUSTER, "namespace": "shop"})
    assert gone.status_code == 404
