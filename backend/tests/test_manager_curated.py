"""Curated views for popular custom resources (ADR 0058): what the list and the overview say."""

from datetime import UTC, datetime
from typing import Any

import pytest

from kubeiq.products.manager import curated, resources
from kubeiq.products.manager.curated import VIEWS, Curated

NOW = datetime(2027, 1, 1, tzinfo=UTC)
CTX: dict[str, Any] = {"now": NOW}


def condition(kind: str, status: str, reason: str = "", message: str = "") -> dict[str, str]:
    return {
        "type": kind,
        "status": status,
        "reason": reason,
        "message": message,
        "lastTransitionTime": "2026-12-30T10:00:00Z",
    }


def facts(found: Curated) -> dict[str, str]:
    return {f.label: f.value for f in found.facts}


def certificate(not_after: str | None, ready: str, message: str = "") -> dict[str, Any]:
    return {
        "apiVersion": "cert-manager.io/v1",
        "kind": "Certificate",
        "metadata": {"name": "shop-tls", "namespace": "shop"},
        "spec": {
            "secretName": "shop-tls",
            "dnsNames": ["shop.example.com", "www.shop.example.com"],
            "issuerRef": {"name": "letsencrypt", "kind": "ClusterIssuer"},
        },
        "status": {
            "conditions": [condition("Ready", ready, "Pending", message)],
            **({"notAfter": not_after, "renewalTime": "2027-02-01T00:00:00Z"} if not_after else {}),
        },
    }


def test_a_valid_certificate_says_when_it_expires_and_renews() -> None:
    found = curated.certificate(certificate("2027-03-02T00:00:00Z", "True"), CTX)
    assert (found.status, found.tone) == ("Ready", "ok")
    assert facts(found)["Expires"] == "2027-03-02 (in 60 days)"
    assert facts(found)["Renews"] == "2027-02-01 (in 31 days)"
    assert facts(found)["Issuer"] == "ClusterIssuer letsencrypt"
    assert "Why not ready" not in facts(found)
    # The issuer is cluster wide, the Secret is in the certificate's namespace.
    assert [(r.label, r.resource, r.namespace, r.name) for r in found.related] == [
        ("Issuer", "clusterissuers", None, "letsencrypt"),
        ("Secret", "secrets", "shop", "shop-tls"),
    ]
    assert found.conditions[0].state == "ok"
    assert found.conditions[0].text == "The certificate is issued, and the Secret holds it"


def test_a_certificate_that_is_not_issued_says_why() -> None:
    why = 'Issuing certificate as Secret does not exist: order "shop-tls-1" is pending'
    found = curated.certificate(certificate(None, "False", why), CTX)
    assert (found.status, found.tone) == ("Not ready", "bad")
    assert why in found.summary
    assert facts(found)["Why not ready"] == why
    assert found.conditions[0].state == "bad"
    assert why in (found.conditions[0].message or "")


def test_expiry_wins_over_the_ready_condition() -> None:
    soon = curated.certificate(certificate("2027-01-06T00:00:00Z", "True"), CTX)
    assert (soon.status, soon.tone) == ("Expires soon", "warning")
    assert "expires in 5 days" in soon.summary
    gone = curated.certificate(certificate("2026-12-20T00:00:00Z", "True"), CTX)
    assert (gone.status, gone.tone) == ("Expired", "bad")
    assert "expired 12 days ago" in gone.summary


def test_an_issuer_says_its_type_and_why_it_cannot_sign() -> None:
    obj = {
        "apiVersion": "cert-manager.io/v1",
        "kind": "Issuer",
        "metadata": {"name": "ca", "namespace": "shop"},
        "spec": {"ca": {"secretName": "ca-key"}},
        "status": {
            "conditions": [condition("Ready", "False", "ErrGetKeyPair", "secret not found")]
        },
    }
    found = curated.issuer(obj, CTX)
    assert (found.status, found.tone, facts(found)["Type"]) == ("Not ready", "bad", "CA")
    assert "secret not found" in found.summary
    assert [(r.resource, r.namespace, r.name) for r in found.related] == [
        ("secrets", "shop", "ca-key")
    ]
    acme = curated.issuer(
        {"spec": {"acme": {"server": "https://acme.example/dir"}}, "status": {}}, CTX
    )
    assert facts(acme) == {"Type": "ACME", "Server": "https://acme.example/dir"}
    assert acme.tone == "warning"  # nothing reported yet is not a failure


def scaled_object(**conditions: str) -> dict[str, Any]:
    return {
        "apiVersion": "keda.sh/v1alpha1",
        "metadata": {"name": "worker", "namespace": "jobs"},
        "spec": {
            "scaleTargetRef": {"name": "worker"},
            "minReplicaCount": 1,
            "maxReplicaCount": 20,
            "triggers": [{"type": "kafka"}, {"type": "cron"}],
        },
        "status": {"conditions": [condition(k, v) for k, v in conditions.items()]},
    }


def test_a_scaled_object_says_target_triggers_and_replicas() -> None:
    context = {**CTX, "autoscalers": {("jobs", "keda-hpa-worker"): (4, 6)}}
    found = curated.scaled_object(scaled_object(Ready="True", Active="True"), context)
    assert (found.status, found.tone) == ("Active", "ok")
    assert facts(found) == {
        "Target": "Deployment worker",
        "Triggers": "kafka, cron",
        "Replicas": "4 now, 6 wanted",
        "Range": "1 to 20",
    }
    assert [(r.label, r.resource, r.name) for r in found.related] == [
        ("Target", "deployments", "worker"),
        ("Autoscaler", "horizontalpodautoscalers", "keda-hpa-worker"),
    ]
    idle = curated.scaled_object(scaled_object(Ready="True", Active="False"), CTX)
    assert (idle.status, idle.tone) == ("Idle", "ok")
    assert "Replicas" not in facts(idle)  # the autoscaler could not be read: no made-up numbers
    broken = curated.scaled_object(scaled_object(Ready="False"), CTX)
    assert (broken.status, broken.tone) == ("Not ready", "bad")
    paused = curated.scaled_object(scaled_object(Ready="True", Paused="True"), CTX)
    assert paused.status == "Paused"


def test_karpenter_pools_and_claims() -> None:
    pool = curated.node_pool(
        {
            "apiVersion": "karpenter.sh/v1",
            "spec": {
                "limits": {"cpu": "1000"},
                "disruption": {"consolidationPolicy": "WhenEmptyOrUnderutilized"},
                "template": {"spec": {"nodeClassRef": {"kind": "EC2NodeClass", "name": "default"}}},
            },
            "status": {
                "resources": {"cpu": "96", "memory": "384Gi", "nodes": "6"},
                "conditions": [condition("Ready", "True")],
            },
        },
        CTX,
    )
    assert (pool.status, pool.tone) == ("Ready", "ok")
    assert facts(pool)["Nodes"] == "6"
    assert facts(pool)["In use"] == "cpu 96, memory 384Gi"
    assert facts(pool)["Limits"] == "cpu 1000"
    assert facts(pool)["Node class"] == "EC2NodeClass default"

    claim = {
        "apiVersion": "karpenter.sh/v1",
        "metadata": {
            "name": "default-abc",
            "labels": {
                "karpenter.sh/nodepool": "default",
                "node.kubernetes.io/instance-type": "m7g.large",
                "topology.kubernetes.io/zone": "eu-west-1a",
                "karpenter.sh/capacity-type": "spot",
            },
        },
        "status": {
            "conditions": [
                condition("Launched", "True"),
                condition(
                    "Registered", "False", "NodeNotFound", "Node not registered with cluster"
                ),
            ]
        },
    }
    waiting = curated.node_claim(claim, CTX)
    assert (waiting.status, waiting.tone) == ("Registering", "warning")
    assert "Node not registered with cluster" in waiting.summary
    assert facts(waiting)["Instance type"] == "m7g.large"
    claim["status"] = {
        "nodeName": "ip-10-0-1-5",
        "conditions": [condition(k, "True") for k in ("Launched", "Registered", "Initialized")],
    }
    ready = curated.node_claim(claim, CTX)
    assert (ready.status, ready.tone) == ("Ready", "ok")
    assert [(r.resource, r.name) for r in ready.related] == [
        ("nodes", "ip-10-0-1-5"),
        ("nodepools", "default"),
    ]


def test_a_gateway_counts_routes_and_says_why_it_takes_no_traffic() -> None:
    obj: dict[str, Any] = {
        "apiVersion": "gateway.networking.k8s.io/v1",
        "metadata": {"name": "public", "namespace": "edge"},
        "spec": {
            "gatewayClassName": "envoy",
            "listeners": [
                {"name": "http", "protocol": "HTTP", "port": 80},
                {"name": "https", "protocol": "HTTPS", "port": 443},
            ],
        },
        "status": {
            "addresses": [{"type": "IPAddress", "value": "203.0.113.10"}],
            "conditions": [condition("Accepted", "True"), condition("Programmed", "True")],
            "listeners": [
                {"name": "http", "attachedRoutes": 2, "conditions": []},
                {
                    "name": "https",
                    "attachedRoutes": 1,
                    "conditions": [
                        condition("ResolvedRefs", "False", "InvalidCertificateRef", "no Secret")
                    ],
                },
            ],
        },
    }
    found = curated.gateway(obj, CTX)
    assert (found.status, found.tone) == ("Programmed", "ok")
    assert facts(found) == {
        "Class": "envoy",
        "Addresses": "203.0.113.10",
        "Listeners": "http HTTP 80, https HTTPS 443",
        "Routes": "3",
    }
    # A listener's own trouble shows even when the gateway as a whole is fine.
    assert [c.type for c in found.conditions] == [
        "Accepted",
        "Programmed",
        "Listener https: ResolvedRefs",
    ]
    obj["status"] = {"conditions": [condition("Accepted", "False", "InvalidParameters", "bad")]}
    refused = curated.gateway(obj, CTX)
    assert (refused.status, refused.tone) == ("Not accepted", "bad")
    assert refused.summary.endswith("The controller says: bad")
    obj["status"] = {}
    assert curated.gateway(obj, CTX).status == "Waiting"


def test_a_route_says_which_backend_is_missing() -> None:
    obj: dict[str, Any] = {
        "apiVersion": "gateway.networking.k8s.io/v1",
        "metadata": {"name": "shop", "namespace": "shop"},
        "spec": {
            "parentRefs": [{"name": "public", "namespace": "edge"}],
            "hostnames": ["shop.example.com"],
            "rules": [
                {
                    "backendRefs": [
                        {"name": "shop", "port": 8080, "weight": 90},
                        {"name": "shop-canary", "port": 8080, "weight": 10},
                    ]
                }
            ],
        },
        "status": {
            "parents": [
                {
                    "parentRef": {"name": "public"},
                    "conditions": [
                        condition("Accepted", "True"),
                        condition(
                            "ResolvedRefs",
                            "False",
                            "BackendNotFound",
                            "service shop-canary not found",
                        ),
                    ],
                }
            ]
        },
    }
    found = curated.http_route(obj, CTX)
    assert (found.status, found.tone) == ("Backend not found", "bad")
    assert "service shop-canary not found" in found.summary
    assert facts(found)["Backends"] == "shop:8080 (90), shop-canary:8080 (10)"
    assert [(r.label, r.resource, r.namespace, r.name) for r in found.related] == [
        ("Gateway", "gateways", "edge", "public"),
        ("Backend", "services", "shop", "shop"),
        ("Backend", "services", "shop", "shop-canary"),
    ]
    obj["status"] = {}
    assert curated.http_route(obj, CTX).status == "Not attached"


def test_a_rollout_says_its_step_and_weight() -> None:
    obj: dict[str, Any] = {
        "apiVersion": "argoproj.io/v1alpha1",
        "metadata": {"name": "shop", "namespace": "shop"},
        "spec": {
            "replicas": 10,
            "strategy": {
                "canary": {
                    "stableService": "shop",
                    "canaryService": "shop-canary",
                    "steps": [
                        {"setWeight": 20},
                        {"pause": {}},
                        {"setWeight": 50},
                        {"pause": {"duration": "10m"}},
                    ],
                }
            },
        },
        "status": {
            "phase": "Paused",
            "message": "CanaryPauseStep",
            "currentStepIndex": 1,
            "readyReplicas": 10,
            "updatedReplicas": 2,
        },
    }
    found = curated.rollout(obj, CTX)
    assert (found.status, found.tone) == ("Paused", "warning")
    assert facts(found) == {
        "Strategy": "Canary",
        "Step": "2 of 4",
        "Weight": "20%",
        "Ready": "10 of 10",
        "Updated": "2",
    }
    assert "takes 20% of traffic" in found.summary
    assert [r.name for r in found.related] == ["shop", "shop-canary"]
    obj["status"] = {"phase": "Healthy", "currentStepIndex": 4, "readyReplicas": 10}
    assert facts(curated.rollout(obj, CTX))["Weight"] == "100%"
    obj["status"] = {"phase": "Degraded", "message": "ProgressDeadlineExceeded"}
    failed = curated.rollout(obj, CTX)
    assert failed.tone == "bad"
    assert "ProgressDeadlineExceeded" in failed.summary


@pytest.mark.parametrize("key", sorted(VIEWS))
def test_no_view_breaks_on_an_object_of_an_unexpected_shape(key: tuple[str, str]) -> None:
    odd: list[dict[str, Any]] = [
        {},
        {"spec": "text", "status": ["list"], "metadata": None},
        {"status": {"conditions": [None, "x", {"type": 5}, {"type": "Ready", "status": 7}]}},
        {"spec": {"rules": [None, {"backendRefs": "x"}], "parentRefs": [3], "listeners": ["a"]}},
    ]
    found = curated.read(None, key[0], key[1], None, odd)
    assert len(found) == len(odd)
    for reading in found:  # read or left to the plain YAML view: never an error
        assert reading is None or reading.status


def test_text_from_the_cluster_is_bounded() -> None:
    found = curated.certificate(certificate(None, "False", "x" * 5000), CTX)
    assert len(found.conditions[0].message or "") <= curated.MAX_TEXT + 90
    assert len(found.summary) < curated.MAX_TEXT + 100


def test_the_list_gets_the_views_columns(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, Any] = {}

    def fake_request(api: Any, method: str, path: str, **kwargs: Any) -> dict[str, Any]:
        seen["path"], seen["query"] = path, kwargs.get("query")
        return {
            "columnDefinitions": [{"name": "Name"}, {"name": "Ready"}, {"name": "Age"}],
            "rows": [
                {"cells": ["shop-tls", "True", "3d"], "object": certificate(None, "True")},
                {"cells": ["odd", "", "3d"], "object": {"metadata": {"name": "odd"}, "spec": 1}},
            ],
        }

    monkeypatch.setattr(resources, "request", fake_request)
    found = resources.list_resources(None, "cert-manager.io", "v1", "certificates", "shop")  # type: ignore[arg-type]
    assert ("includeObject", "Object") in seen["query"]
    assert [c.name for c in found.columns] == [
        "Name",
        "Status",
        "Expires",
        "Renews",
        "Issuer",
        "Secret",
        "Age",
    ]
    first = found.rows[0]
    assert first.cells == [
        "shop-tls",
        "Ready",
        "",
        "",
        "ClusterIssuer letsencrypt",
        "shop-tls",
        None,
    ]
    assert first.extra == {"status": "Ready", "tone": "ok"}
    assert found.rows[1].name == "odd"
    assert len(found.rows[1].cells) == len(found.columns)


def test_the_overview_comes_with_the_object(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        resources, "request", lambda *a, **k: certificate("2027-03-02T00:00:00Z", "True")
    )
    found = resources.get_object(None, "cert-manager.io", "v1", "certificates", "shop", "shop-tls")  # type: ignore[arg-type]
    assert found.curated is not None
    assert found.curated.status == "Ready"
    monkeypatch.setattr(resources, "request", lambda *a, **k: {"kind": "ConfigMap"})
    plain = resources.get_object(None, "", "v1", "configmaps", "shop", "x")  # type: ignore[arg-type]
    assert plain.curated is None
