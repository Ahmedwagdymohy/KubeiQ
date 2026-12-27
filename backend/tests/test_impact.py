"""What a change would affect, shown before it is confirmed (ADR 0021)."""

import json
import time
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient
from kubernetes.client import ApiClient
from kubernetes.client.exceptions import ApiException

from kubeiq.collectors import listing
from kubeiq.collectors.models import Gap, Scope
from kubeiq.products.manager import api as manager_api
from kubeiq.products.manager.impact import Impact, ImpactQuery, analyse, reading, rules
from tests.test_settings import KUBECONFIG

CLUSTER = "upload:staging/staging"
TYPES = {
    "services": "V1Service",
    "ingresses": "V1Ingress",
    "poddisruptionbudgets": "V1PodDisruptionBudget",
    "horizontalpodautoscalers": "V2HorizontalPodAutoscaler",
    "persistentvolumeclaims": "V1PersistentVolumeClaim",
    "pods": "V1Pod",
}


def typed(kind: str, obj: dict[str, Any]) -> Any:
    return ApiClient().deserialize(json.dumps(obj), TYPES[kind], "application/json")


def meta(name: str, namespace: str = "shop", **kw: Any) -> dict[str, Any]:
    return {"name": name, "namespace": namespace, **kw}


def owner(kind: str, name: str) -> list[dict[str, Any]]:
    return [{"apiVersion": "v1", "kind": kind, "name": name, "uid": "u", "controller": True}]


def pod(name: str, app: str = "web", namespace: str = "shop", **kw: Any) -> dict[str, Any]:
    """A running pod of the Deployment ``app``, unless ``owners`` says otherwise."""
    owners = kw.pop("owners", owner("ReplicaSet", f"{app}-7f9c"))
    spec = {"containers": [{"name": "app", "image": "app:1"}], **kw.pop("spec", {})}
    return {
        "metadata": meta(
            name,
            namespace,
            labels={"app": app, "pod-template-hash": "7f9c"},
            ownerReferences=owners,
            **kw,
        ),
        "spec": spec,
        "status": {"phase": "Running"},
    }


SERVICE = {"metadata": meta("web"), "spec": {"selector": {"app": "web"}}}
INGRESS = {
    "metadata": meta("web"),
    "spec": {
        "tls": [{"secretName": "web-tls"}],
        "rules": [
            {
                "host": "shop.example.com",
                "http": {
                    "paths": [
                        {
                            "path": "/",
                            "pathType": "Prefix",
                            "backend": {"service": {"name": "web", "port": {"number": 80}}},
                        }
                    ]
                },
            }
        ],
    },
}
BUDGET = {
    "metadata": meta("web"),
    "spec": {"minAvailable": 2, "selector": {"matchLabels": {"app": "web"}}},
    "status": {
        "disruptionsAllowed": 1,
        "currentHealthy": 3,
        "desiredHealthy": 2,
        "expectedPods": 3,
    },
}
AUTOSCALER = {
    "metadata": meta("web"),
    "spec": {
        "scaleTargetRef": {"kind": "Deployment", "name": "web"},
        "minReplicas": 2,
        "maxReplicas": 6,
    },
    "status": {"desiredReplicas": 3},
}
# A route of another team, in another namespace, that sends traffic to this Service.
ROUTE = {
    "metadata": meta("partner-secret-launch", "edge"),
    "spec": {
        "hostnames": ["launch.example.com"],
        "rules": [{"backendRefs": [{"name": "web", "namespace": "shop"}]}],
    },
}
DEPLOYMENT = {
    "metadata": meta("web"),
    "spec": {
        "replicas": 3,
        "selector": {"matchLabels": {"app": "web"}},
        "template": {"metadata": {"labels": {"app": "web"}}},
    },
}


class Cluster:
    """A cluster that answers the reads of the impact check."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.objects: dict[str, dict[str, Any]] = {"/deployments/web": DEPLOYMENT}
        self.lists: dict[str, list[dict[str, Any]]] = {
            "services": [SERVICE],
            "ingresses": [INGRESS],
            "poddisruptionbudgets": [BUDGET],
            "horizontalpodautoscalers": [AUTOSCALER],
        }
        self.routes: list[dict[str, Any]] = []
        self.pods = [pod(f"web-{i}") for i in range(3)]
        self.gaps: list[Gap] = []
        self.reads: list[str] = []
        cluster = self

        def request(_: Any, method: str, path: str, **__: Any) -> Any:
            assert method == "GET"
            cluster.reads.append(path)
            for ending, obj in cluster.objects.items():
                if path.endswith(ending):
                    return obj
            raise ApiException(status=404)

        def list_kinds(_: Any, scope: Scope, names: list[str], **kw: Any) -> Any:
            assert kw["limit"] and kw["timeout"][1] <= 5  # bounded and quick
            broken = {g.collector for g in cluster.gaps}
            return (
                {
                    n: [] if n in broken else [typed(n, o) for o in cluster.lists.get(n, [])]
                    for n in names
                },
                [g for g in cluster.gaps if g.collector in names],
            )

        def list_gateway_api(_: Any, scope: Scope, names: tuple[str, ...], *a: Any) -> Any:
            return {n: cluster.routes if n == "httproutes" else [] for n in names}, []

        class Core:
            def __init__(self, _: Any) -> None: ...

            def list_namespaced_pod(self, namespace: str, **kw: Any) -> Any:
                assert kw["limit"] and kw["_request_timeout"]
                return self._answer(
                    [p for p in cluster.pods if p["metadata"]["namespace"] == namespace]
                )

            def list_pod_for_all_namespaces(self, **kw: Any) -> Any:
                assert kw["field_selector"] == "spec.nodeName=n1"
                return self._answer(cluster.pods)

            def _answer(self, pods: list[dict[str, Any]]) -> Any:
                return SimpleNamespace(items=[typed("pods", p) for p in pods], metadata=None)

        monkeypatch.setattr(reading, "request", request)
        monkeypatch.setattr(rules, "request", request)
        monkeypatch.setattr(listing, "list_kinds", list_kinds)
        monkeypatch.setattr(listing, "list_gateway_api", list_gateway_api)
        monkeypatch.setattr(reading, "CoreV1Api", Core)

    def ask(self, action: str, resource: str, name: str = "web", **kw: Any) -> Impact:
        readable = kw.pop("readable", lambda namespace: True)
        fields: dict[str, Any] = {"group": "", "namespace": "shop", **kw}
        query = ImpactQuery(
            cluster_id="c", action=action, version="v1", resource=resource, name=name, **fields
        )
        return analyse(ApiClient(), query, readable)


@pytest.fixture
def cluster(monkeypatch: pytest.MonkeyPatch) -> Cluster:
    return Cluster(monkeypatch)


def said(impact: Impact) -> dict[str, tuple[str, list[str]]]:
    return {
        e.text: (e.tone, [f"{o.kind}/{o.namespace}/{o.name}" for o in e.objects])
        for e in impact.effects
    }


def test_scaling_to_zero_shows_what_loses_the_pods(cluster: Cluster) -> None:
    impact = cluster.ask("scale", "deployments", group="apps", replicas=0)
    assert said(impact) == {
        "All 3 pods stop": ("danger", []),
        "Services that stop reaching it": ("danger", ["Service/shop/web"]),
        "Routes from outside that stop reaching it": ("danger", ["Ingress/shop/web"]),
        "A disruption budget covers these pods. It holds back drains, not this change": (
            "warning",
            ["PodDisruptionBudget/shop/web"],
        ),
        "Its autoscaler pauses until the replicas are above 0": (
            "info",
            ["HorizontalPodAutoscaler/shop/web"],
        ),
    }
    route = next(e for e in impact.effects if e.text.startswith("Routes"))
    assert route.objects[0].detail == "shop.example.com"
    assert impact.checked and impact.unchecked == []


@pytest.mark.parametrize(
    ("replicas", "tone", "text"),
    [
        (1, "warning", "Its autoscaler keeps it between 2 and 6 replicas and will undo this"),
        (9, "warning", "Its autoscaler keeps it between 2 and 6 replicas and will undo this"),
        (5, "warning", "Its autoscaler picks the replicas (2 to 6) and may change this again"),
    ],
)
def test_an_autoscaler_that_fights_the_scale(
    cluster: Cluster, replicas: int, tone: str, text: str
) -> None:
    impact = said(cluster.ask("scale", "deployments", group="apps", replicas=replicas))
    assert impact[text] == (tone, ["HorizontalPodAutoscaler/shop/web"])
    assert ("2 pods added to the 3 there now" in impact) == (replicas == 5)
    assert ("2 of 3 pods stop" in impact) == (replicas == 1)


def test_traffic_is_found_when_no_pod_runs(cluster: Cluster) -> None:
    cluster.pods = []
    stopped = DEPLOYMENT | {"spec": DEPLOYMENT["spec"] | {"replicas": 0}}  # type: ignore[operator]
    cluster.objects["/deployments/web"] = stopped
    impact = said(cluster.ask("delete", "deployments", group="apps"))
    assert impact["It runs no pods now"] == ("info", [])
    assert impact["Services that stop reaching it"][1] == ["Service/shop/web"]


@pytest.mark.parametrize(
    ("spec", "tone", "text"),
    [
        ({}, "info", "3 pods replaced one by one"),
        ({"replicas": 1}, "info", "Its pod is replaced"),
        ({"replicas": 0}, "info", "It runs no pods now, so nothing restarts"),
        (
            {"strategy": {"type": "Recreate"}},
            "danger",
            "Its strategy is Recreate: 3 pods stop before new ones start",
        ),
        (
            {"updateStrategy": {"type": "OnDelete"}},
            "warning",
            "Its strategy is OnDelete: 3 pods change only when you delete them",
        ),
    ],
)
def test_a_restart_depends_on_the_strategy(
    cluster: Cluster, spec: dict[str, Any], tone: str, text: str
) -> None:
    cluster.objects["/deployments/web"] = DEPLOYMENT | {"spec": DEPLOYMENT["spec"] | spec}  # type: ignore[operator]
    impact = said(cluster.ask("restart", "deployments", group="apps"))
    assert impact[text] == (tone, [])
    assert impact["Services that send traffic to it"] == ("info", ["Service/shop/web"])
    assert not any("autoscaler" in t or "budget" in t for t in impact)


@pytest.mark.parametrize("policy", [None, "Delete"])
def test_a_stateful_sets_claims(cluster: Cluster, policy: str | None) -> None:
    cluster.objects["/statefulsets/db"] = {
        "metadata": meta("db"),
        "spec": {
            "replicas": 2,
            "selector": {"matchLabels": {"app": "db"}},
            "template": {"metadata": {"labels": {"app": "db"}}},
            "volumeClaimTemplates": [{"metadata": {"name": "data"}}],
            **({"persistentVolumeClaimRetentionPolicy": {"whenScaled": policy}} if policy else {}),
        },
    }
    cluster.pods = []
    cluster.lists["persistentvolumeclaims"] = [
        {"metadata": meta(name), "spec": {"accessModes": ["ReadWriteOnce"]}, "status": {}}
        for name in ("data-db-0", "data-db-1", "other")
    ]
    impact = said(cluster.ask("scale", "statefulsets", "db", group="apps", replicas=1))
    text, tone = (
        ("Its volume claims are deleted too, with their data", "danger")
        if policy
        else ("Its volume claims and their data stay", "info")
    )
    assert impact[text] == (tone, ["PersistentVolumeClaim/shop/data-db-1"])


def test_a_replica_set_comes_back(cluster: Cluster) -> None:
    owned = {
        "metadata": meta("web-7f9c", ownerReferences=owner("Deployment", "web")),
        "spec": DEPLOYMENT["spec"],
    }
    cluster.objects["/replicasets/web-7f9c"] = owned
    impact = said(cluster.ask("delete", "replicasets", "web-7f9c", group="apps"))
    assert impact["Its owner creates it again"] == ("warning", ["Deployment/shop/web"])


def test_deleting_a_pod(cluster: Cluster) -> None:
    cluster.pods = [pod("web-0")]
    impact = said(cluster.ask("delete", "pods", "web-0"))
    assert impact["A new pod replaces it, started by"] == ("info", ["Deployment/shop/web"])
    assert impact["Services that send traffic to it"][0] == "info"
    cluster.pods = [pod("web-0", owners=[])]
    impact = said(cluster.ask("delete", "pods", "web-0"))
    assert impact["Nothing starts it again: no controller owns this pod"][0] == "danger"
    assert impact["Services that stop reaching it"][0] == "danger"


def test_deleting_a_service_counts_routes_the_user_may_not_read(cluster: Cluster) -> None:
    cluster.objects["/services/web"] = SERVICE
    cluster.routes = [ROUTE]
    impact = cluster.ask("delete", "services", readable=lambda namespace: namespace == "shop")
    effect = next(e for e in impact.effects if "nowhere to go" in e.text)
    assert [o.kind for o in effect.objects] == ["Ingress"] and effect.hidden == 1
    assert "edge" not in impact.model_dump_json() and "launch" not in impact.model_dump_json()
    everything = cluster.ask("delete", "services")
    effect = next(e for e in everything.effects if "nowhere to go" in e.text)
    assert [o.name for o in effect.objects] == ["web", "partner-secret-launch"]
    assert effect.hidden == 0


def test_deleting_configuration_never_reads_it(cluster: Cluster) -> None:
    cluster.pods = [
        pod("web-0", spec={"volumes": [{"name": "c", "configMap": {"name": "settings"}}]}),
        pod("job-0", app="job", spec={"imagePullSecrets": [{"name": "web-tls"}]}),
    ]
    impact = said(cluster.ask("delete", "configmaps", "settings"))
    text = "1 pod uses it. Running ones go on, new ones may not start"
    assert impact == {text: ("danger", ["Deployment/shop/web"])}
    impact = said(cluster.ask("delete", "secrets", "web-tls"))
    assert impact == {
        text: ("danger", ["Deployment/shop/job"]),
        "HTTPS uses it as a certificate": ("danger", ["Ingress/shop/web"]),
    }
    assert cluster.reads == []


def test_deleting_a_claim_says_what_happens_to_the_data(cluster: Cluster) -> None:
    cluster.objects["/persistentvolumeclaims/data"] = {"spec": {"volumeName": "pv-1"}}
    cluster.objects["/persistentvolumes/pv-1"] = {
        "spec": {"persistentVolumeReclaimPolicy": "Delete"}
    }
    claim = {"name": "d", "persistentVolumeClaim": {"claimName": "data"}}
    cluster.pods = [pod("web-0", spec={"volumes": [claim]}), pod("web-1")]
    impact = said(cluster.ask("delete", "persistentvolumeclaims", "data"))
    assert impact == {
        "Its volume is deleted with it, and the data is lost": ("danger", []),
        "1 pod mounts it. The claim is deleted once none does": (
            "warning",
            ["Deployment/shop/web"],
        ),
    }


def test_deleting_what_protects_pods(cluster: Cluster) -> None:
    cluster.objects["/poddisruptionbudgets/web"] = BUDGET
    impact = said(cluster.ask("delete", "poddisruptionbudgets", group="policy"))
    text = "3 pods no longer covered: drains may stop them all at once"
    assert impact == {text: ("warning", ["Deployment/shop/web"])}


def drain(cluster: Cluster, **kw: Any) -> Impact:
    return cluster.ask("drain", "nodes", "n1", namespace=None, **kw)


def test_a_drain_shows_what_moves_what_is_lost_and_what_is_held_back(cluster: Cluster) -> None:
    cluster.pods += [
        pod("debug", app="debug", owners=[]),
        pod("proxy", app="proxy", namespace="kube-system", owners=owner("DaemonSet", "proxy")),
        pod("etcd", app="etcd", namespace="kube-system", owners=owner("Node", "n1"))
        | {
            "metadata": meta(
                "etcd", "kube-system", annotations={"kubernetes.io/config.mirror": "x"}
            )
        },
        pod("ledger", app="ledger", namespace="bank"),
    ]
    impact = drain(cluster, readable=lambda namespace: namespace == "shop")
    assert said(impact) == {
        "1 pod stops for good: no controller starts another": ("danger", ["Pod/shop/debug"]),
        "Disruption budgets block part of this: 2 pods stay on the node for now": (
            "danger",
            ["PodDisruptionBudget/shop/web"],
        ),
        "2 pods stop here. New ones need room on other nodes": ("warning", ["Deployment/shop/web"]),
        "Services have fewer pods until the new ones are ready": ("info", ["Service/shop/web"]),
        "2 DaemonSet or static pods stay on the node": ("info", []),
    }
    held = next(e for e in impact.effects if "budgets" in e.text)
    assert held.objects[0].detail == "asks for at least 2 available, allows 1 of 3 now"
    assert next(e for e in impact.effects if "room" in e.text).hidden == 1
    assert "ledger" not in impact.model_dump_json()


def test_long_lists_are_cut_and_counted(cluster: Cluster) -> None:
    cluster.lists = {}
    cluster.pods = [pod(f"p-{i}", app=f"app-{i}") for i in range(20)]
    [effect] = drain(cluster).effects
    assert len(effect.objects) == 6 and effect.more == 14


def test_what_could_not_be_read_is_said(cluster: Cluster) -> None:
    cluster.gaps = [
        Gap(collector="poddisruptionbudgets", error="Forbidden"),
        Gap(collector="services", error="Only the first 1000 were read"),
    ]
    impact = cluster.ask("delete", "deployments", group="apps")
    assert impact.checked
    assert impact.unchecked == ["disruption budgets", "Services beyond the first 1000"]


def test_a_failed_check_says_so_instead_of_failing(
    cluster: Cluster, monkeypatch: pytest.MonkeyPatch
) -> None:
    gone = cluster.ask("delete", "deployments", "gone", group="apps")
    assert (gone.checked, gone.error) == (False, "It is not in the cluster any more")

    def broken(*_: Any, **__: Any) -> Any:
        raise RuntimeError("boom")

    monkeypatch.setattr(listing, "list_kinds", broken)
    failed = cluster.ask("delete", "deployments", group="apps")
    assert (failed.checked, failed.effects) == (False, [])
    assert cluster.ask("delete", "widgets", group="example.com").known is False


def test_a_large_node_is_checked_quickly(cluster: Cluster) -> None:
    cluster.lists["services"] = [
        {"metadata": meta(f"s-{i}"), "spec": {"selector": {"app": f"app-{i}"}}} for i in range(1000)
    ]
    cluster.pods = [pod(f"p-{i}", app=f"app-{i}") for i in range(500)]
    started = time.perf_counter()
    assert drain(cluster).checked
    assert time.perf_counter() - started < 4  # about 0.4 s, half of it building the fake


# The API: who may ask, and a check that never blocks.


@pytest.fixture
def viewer(client: TestClient) -> TestClient:
    """A viewer of the shop namespace only."""
    client.post("/api/v1/settings/kubeconfigs", json={"name": "staging", "content": KUBECONFIG})
    user = client.post("/api/v1/users", json={"username": "viewer", "password": "viewer-pass"})
    client.post(
        "/api/v1/projects",
        json={
            "name": "Shop",
            "scopes": [{"cluster_id": CLUSTER, "namespaces": ["shop"]}],
            "members": [{"user_id": user.json()["id"], "role": "viewer"}],
        },
    )
    signed_in = TestClient(client.app)
    signed_in.post("/api/v1/auth/login", json={"username": "viewer", "password": "viewer-pass"})
    return signed_in


def params(**kw: Any) -> dict[str, Any]:
    base = {"cluster_id": CLUSTER, "action": "delete", "version": "v1", "resource": "services"}
    return base | {"namespace": "shop", "name": "web"} | kw


def test_a_viewer_asks_only_about_their_namespaces(viewer: TestClient, cluster: Cluster) -> None:
    cluster.objects["/services/web"] = SERVICE
    cluster.routes = [ROUTE]
    url = "/api/v1/manager/impact"
    allowed = viewer.get(url, params=params())
    assert allowed.status_code == 200
    effect = next(e for e in allowed.json()["effects"] if "nowhere to go" in e["text"])
    assert effect["hidden"] == 1
    assert "partner-secret-launch" not in allowed.text and "edge" not in allowed.text

    assert viewer.get(url, params=params(namespace="bank")).status_code == 403
    assert viewer.get(url, params=params(cluster_id="upload:other/other")).status_code == 403
    node = {"action": "drain", "resource": "nodes", "name": "n1"}
    without_namespace = {k: v for k, v in params(**node).items() if k != "namespace"}
    assert viewer.get(url, params=without_namespace).status_code == 403
    # Naming an allowed namespace does not open the rest of the cluster.
    assert viewer.get(url, params=params(**node)).status_code == 422
    everything = params(resource="namespaces", name="bank")
    assert viewer.get(url, params=everything).status_code == 422


def test_bad_questions_are_refused(client: TestClient, viewer: TestClient) -> None:
    url = "/api/v1/manager/impact"
    assert client.get(url, params=params(name="..")).status_code == 422
    assert client.get(url, params=params(action="explode")).status_code == 422
    assert client.get(url, params=params(action="scale", replicas=-1)).status_code == 422
    assert client.get(url, params=params(cluster_id="upload:gone/gone")).status_code == 404
    assert client.get(url, params=params(), headers={"Authorization": ""}).status_code == 401


def test_a_slow_cluster_does_not_hold_the_confirmation(
    client: TestClient, viewer: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(manager_api, "IMPACT_SECONDS", 0.05)
    monkeypatch.setattr(manager_api.impact, "analyse", lambda *a: time.sleep(0.3))
    answer = client.get("/api/v1/manager/impact", params=params())
    assert answer.status_code == 200
    assert answer.json()["checked"] is False
    assert answer.json()["error"] == "The cluster took too long to answer"
