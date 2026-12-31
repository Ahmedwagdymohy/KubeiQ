"""Relations shared by the Cluster Map and the impact check (ADR 0021)."""

import time
from types import SimpleNamespace as Obj
from typing import Any

import pytest
from kubernetes.client import ApiClient
from kubernetes.client.exceptions import ApiException

from kubeiq.collectors import listing
from kubeiq.collectors.models import Scope
from kubeiq.detectors.correlate import correlate
from kubeiq.detectors.registry import run_detectors
from kubeiq.products.map import collector
from kubeiq.products.map.builder import build_map
from kubeiq.relations import resources as convert
from kubeiq.relations.edges import build_edges, pointing_at
from kubeiq.relations.models import PodSelector, Requirement, Resource
from tests import scale


def pod(name: str, namespace: str = "shop", **kw: Any) -> Resource:
    return Resource(kind="Pod", name=name, namespace=namespace, **kw)


def pairs(*resources: Resource) -> set[tuple[str, str]]:
    return {(e.source, e.target) for e in build_edges(resources)}


def test_a_service_reaches_only_pods_with_every_label_in_its_namespace() -> None:
    service = Resource(
        kind="Service", name="web", namespace="shop", selector={"app": "web", "tier": "front"}
    )
    found = pairs(
        service,
        pod("a", labels={"app": "web", "tier": "front", "x": "1"}),
        pod("b", labels={"app": "web"}),
        pod("c", namespace="other", labels={"app": "web", "tier": "front"}),
    )
    assert found == {("Service/shop/web", "Pod/shop/a")}
    headless = Resource(kind="Service", name="external", namespace="shop")
    assert pairs(headless, pod("a", labels={"app": "web"})) == set()


def test_policies_select_by_expressions_and_an_empty_selector_takes_the_namespace() -> None:
    a, b = pod("a", labels={"app": "web"}), pod("b", labels={"app": "db"})
    everything = Resource(
        kind="NetworkPolicy", name="deny", namespace="shop", pod_selector=PodSelector()
    )
    assert pairs(everything, a, b) == {
        ("NetworkPolicy/shop/deny", "Pod/shop/a"),
        ("NetworkPolicy/shop/deny", "Pod/shop/b"),
    }
    # It covers both apps without joining them into one.
    assert {e.shared for e in build_edges([everything, a, b])} == {"source"}

    def selects(operator: str, values: list[str]) -> list[str]:
        policy = everything.model_copy(
            update={
                "pod_selector": PodSelector(
                    expressions=[Requirement(key="app", operator=operator, values=values)]
                )
            }
        )
        return sorted(t.rsplit("/", 1)[1] for _, t in pairs(policy, a, b))

    assert selects("In", ["web"]) == ["a"]
    assert selects("NotIn", ["web"]) == ["b"]
    assert selects("Exists", []) == ["a", "b"]
    assert selects("DoesNotExist", []) == []
    assert selects("SomethingNew", []) == []


ROUTE = {
    "metadata": {"name": "shop", "namespace": "edge"},
    "spec": {
        "hostnames": ["shop.example.com"],
        "parentRefs": [{"name": "public", "namespace": "infra"}],
        "rules": [
            {
                "backendRefs": [
                    {"name": "web", "namespace": "shop", "port": 80},
                    {"name": "local", "port": 80},
                    {"kind": "Bucket", "group": "storage.example.com", "name": "assets"},
                ]
            }
        ],
    },
}


def test_routes_reach_gateways_and_services_in_other_namespaces() -> None:
    route = convert.http_route(ROUTE)
    assert route.facts == {"Hosts": "shop.example.com", "Gateway": "infra/public"}
    gateway = convert.gateway(
        {
            "metadata": {"name": "public", "namespace": "infra"},
            "spec": {
                "gatewayClassName": "envoy",
                "listeners": [
                    {
                        "protocol": "HTTPS",
                        "port": 443,
                        "tls": {"certificateRefs": [{"name": "public-tls"}]},
                    }
                ],
            },
            "status": {"addresses": [{"value": "203.0.113.7"}]},
        }
    )
    assert gateway.facts == {
        "Class": "envoy",
        "Listens on": "HTTPS 443",
        "Address": "203.0.113.7",
    }
    assert gateway.refs == {"Secret": ["public-tls"]}
    web = Resource(kind="Service", name="web", namespace="shop")
    local = Resource(kind="Service", name="local", namespace="edge")
    edges = build_edges([route, gateway, web, local])
    assert {(e.target, e.shared) for e in edges} == {
        ("Gateway/infra/public", "target"),
        ("Service/shop/web", None),
        ("Service/edge/local", None),
    }


def test_a_route_its_gateway_refuses_is_a_warning() -> None:
    refused = ROUTE | {
        "status": {
            "parents": [
                {
                    "conditions": [
                        {"type": "Accepted", "status": "True", "reason": "Accepted"},
                        {"type": "ResolvedRefs", "status": "False", "reason": "BackendNotFound"},
                    ]
                }
            ]
        }
    }
    route = convert.http_route(refused)
    assert (route.status, route.reason) == ("warning", "ResolvedRefs is false: BackendNotFound")


def test_claims_of_a_stateful_set_belong_to_it_even_when_no_pod_mounts_them() -> None:
    db = Resource(kind="StatefulSet", name="db", namespace="shop", claim_templates=["data"])

    def claim(name: str) -> Resource:
        return Resource(kind="PersistentVolumeClaim", name=name, namespace="shop")

    running = pod("db-0", owner="StatefulSet/db", refs={"PersistentVolumeClaim": ["data-db-0"]})
    found = pairs(db, running, claim("data-db-0"), claim("data-db-1"), claim("data-dbx-0"))
    assert found == {
        ("Pod/shop/db-0", "StatefulSet/shop/db"),
        ("PersistentVolumeClaim/shop/data-db-0", "Pod/shop/db-0"),
        ("PersistentVolumeClaim/shop/data-db-1", "StatefulSet/shop/db"),
    }


def test_pointing_at_keeps_the_kinds_asked_for() -> None:
    web = pod("a", labels={"app": "web"})
    service = Resource(kind="Service", name="web", namespace="shop", selector={"app": "web"})
    policy = Resource(
        kind="NetworkPolicy", name="deny", namespace="shop", pod_selector=PodSelector()
    )
    edges = build_edges([web, service, policy])
    assert pointing_at(edges, [web.ref], {"Service"}) == [service.ref]


def test_network_policy_facts() -> None:
    policy = Obj(
        metadata=Obj(name="deny", namespace="shop", labels=None),
        spec=Obj(
            pod_selector=Obj(match_labels=None, match_expressions=None),
            policy_types=["Ingress", "Egress"],
            ingress=None,
            egress=[Obj()],
        ),
    )
    assert convert.network_policy(policy).facts == {
        "Controls": "ingress and egress",
        "Applies to": "every pod in the namespace",
        "Allows no": "ingress",
    }


def test_a_cluster_without_the_gateway_api_has_no_gap(monkeypatch: pytest.MonkeyPatch) -> None:
    status = {"gateways": 404, "httproutes": 404, "grpcroutes": 403}

    def missing(self: Any, group: str, version: str, plural: str, **kw: Any) -> Any:
        if status[plural] == 200:
            return {"items": [ROUTE]}
        raise ApiException(status=status[plural], reason="no")

    monkeypatch.setattr(listing.CustomObjectsApi, "list_cluster_custom_object", missing)
    found, gaps = listing.list_gateway_api(ApiClient(), Scope(cluster_id="c"))
    assert found == {"gateways": [], "httproutes": [], "grpcroutes": []}
    assert gaps == []  # "forbidden" is also the answer for a kind that is not installed

    status |= {"gateways": 403, "httproutes": 200, "grpcroutes": 403}
    found, gaps = listing.list_gateway_api(ApiClient(), Scope(cluster_id="c"))
    assert found["httproutes"] == [ROUTE]
    assert [g.collector for g in gaps] == ["gateways", "grpcroutes"]


def test_the_map_collects_routes_and_policies(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        listing, "list_kinds", lambda api, scope, names: ({name: [] for name in names}, [])
    )
    monkeypatch.setattr(
        listing, "list_gateway_api", lambda api, scope: ({"httproutes": [ROUTE]}, [])
    )
    names = [{"namespace": "edge", "name": n} for n in ("kube-root-ca.crt", "settings")]
    body = {"items": [{"metadata": m} for m in names]}
    monkeypatch.setattr(collector, "request", lambda *_, **__: body)
    resources, configmaps, gaps = collector.collect(ApiClient(), Scope(cluster_id="c"))
    assert configmaps == ["edge/settings"]
    assert [r.ref for r in resources] == ["HTTPRoute/edge/shop"]
    assert gaps == []


@pytest.mark.parametrize("namespaces", [50, 1])
def test_a_map_of_5000_objects_is_built_quickly(namespaces: int) -> None:
    """Relations and health for a large cluster, spread out or all in one namespace. It takes
    about 0.2 s on a laptop; the bound leaves room for a slow CI machine and still fails if
    relations go back to comparing every pair."""
    bundle, extras, configmaps = scale.cluster(5000, namespaces)
    seconds = float("inf")
    for _ in range(3):  # the best of three: a busy machine is not a slow map
        started = time.perf_counter()
        result = build_map(bundle, extras, configmaps, correlate(run_detectors(bundle)))
        body = result.model_dump_json()
        seconds = min(seconds, time.perf_counter() - started)
    assert 4900 < len(result.nodes) <= 5000 and len(result.edges) > 10_000
    assert result.workloads is not None and result.workloads.failing == 20
    assert len(body) < 5_000_000
    assert seconds < 3
