"""Fleet search, inventory and compare: within each caller's access, bounded, never a Secret's
value, and one broken cluster does not break the answer."""

import asyncio
import threading
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient
from urllib3.exceptions import ConnectTimeoutError

from kubeiq.api.v1 import fleet as fleet_api
from kubeiq.clusters.base import ClusterStatus
from kubeiq.clusters.registry import ClusterRegistry
from kubeiq.fleet import clusters as fleet_clusters
from kubeiq.fleet import compare, inventory, search
from kubeiq.products.manager import resources as manager_resources
from tests.fake_fleet import FakeCluster, install, node, obj, workload
from tests.test_settings import KUBECONFIG

STAGING, PRODUCTION = "upload:staging/staging", "upload:production/production"
PASSWORD = "postgres://shop:hunter2hunter2@db.internal/shop"  # noqa: S105 - what must not show


@pytest.fixture(autouse=True)
def _unthrottled() -> None:
    fleet_api.fresh_reads._failures.clear()
    fleet_clusters._lines.clear()


def secret(name: str, namespace: str = "shop") -> dict[str, Any]:
    return obj(name, namespace, data={"password": "aHVudGVyMg=="})


@pytest.fixture
def fleet(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> dict[str, FakeCluster]:
    """Two clusters that run the same shop, production a version behind and set up differently."""
    for name, address in (("staging", "10.0.0.1"), ("production", "10.0.0.2")):
        content = KUBECONFIG.replace("staging", name).replace("10.0.0.1", address)
        added = client.post("/api/v1/settings/kubeconfigs", json={"name": name, "content": content})
        assert added.status_code == 201

    async def connected(self: ClusterRegistry, cluster_id: str) -> ClusterStatus:
        return ClusterStatus(reachable=True, version="v1.31.2", can_read=True)

    monkeypatch.setattr(ClusterRegistry, "check", connected)
    staging, production = FakeCluster(), FakeCluster()
    install(monkeypatch, {"https://10.0.0.1:6443": staging, "https://10.0.0.2:6443": production})

    staging.add(
        "deployments",
        workload(
            "checkout",
            "registry.example/shop/checkout:2.0.0",
            replicas=1,
            env=[
                {"name": "LOG_LEVEL", "value": "debug"},
                {"name": "DATABASE_URL", "value": PASSWORD},
                {"name": "API_KEY", "valueFrom": {"secretKeyRef": {"name": "keys", "key": "api"}}},
            ],
            volumes=[{"name": "config", "configMap": {"name": "checkout-config"}}],
            imagePullSecrets=[{"name": "registry-login"}],
        ),
        workload("web"),
        workload("only-staging"),
        workload("checkout", namespace="billing"),
    )
    production.add(
        "deployments",
        workload(
            "checkout",
            "registry.example/shop/checkout:1.9.3",
            replicas=4,
            env=[
                {"name": "LOG_LEVEL", "value": "info"},
                {"name": "DATABASE_URL", "value": PASSWORD.replace("hunter2hunter2", "other-one")},
                {"name": "API_KEY", "valueFrom": {"secretKeyRef": {"name": "keys", "key": "api"}}},
            ],
            volumes=[{"name": "config", "configMap": {"name": "checkout-config"}}],
        ),
        workload("web"),
    )
    staging.add(
        "configmaps",
        obj("checkout-config", data={"TIMEOUT": "30", "FLAGS": "a,b", "DB_PASSWORD": "one"}),
        obj("kube-root-ca.crt", data={"ca.crt": "staging"}),
        obj(
            "sh.helm.release.v1.shop.v3",
            metadata={"labels": {"owner": "helm"}},
            data={"release": "values"},
        ),
    )
    production.add(
        "configmaps",
        obj("checkout-config", data={"TIMEOUT": "5", "DB_PASSWORD": "two", "REGION": "eu"}),
        obj("kube-root-ca.crt", data={"ca.crt": "production"}),
    )
    staging.add("secrets", secret("keys"), secret("registry-login"), secret("checkout-tls"))
    production.add("secrets", secret("keys"), secret("sh.helm.release.v1.shop.v9"))
    port = {"name": "http", "port": 80, "targetPort": 8080}
    staging.add("services", obj("checkout", spec={"type": "ClusterIP", "ports": [port]}))
    production.add("services", obj("checkout", spec={"type": "LoadBalancer", "ports": [port]}))
    for cluster in (staging, production):
        cluster.add("namespaces", obj("shop", None), obj("billing", None))
        cluster.add("nodes", node("node-1", provider_id="kind://docker/kq/node-1"))
    in_projects = [{"cluster_id": STAGING, "namespaces": []}, {"cluster_id": PRODUCTION}]
    created = client.post("/api/v1/projects", json={"name": "Shop", "scopes": in_projects})
    assert created.status_code == 201, created.text
    return {"staging": staging, "production": production}


def member(client: TestClient, scopes: list[dict[str, Any]]) -> TestClient:
    """Someone whose only project gives them these scopes, signed in."""
    user = client.post("/api/v1/users", json={"username": "dev", "password": "dev-password"})
    project = client.get("/api/v1/projects").json()[0]
    changed = client.put(
        f"/api/v1/projects/{project['id']}",
        json={
            "name": "Shop",
            "scopes": scopes,
            "members": [{"user_id": user.json()["id"], "role": "viewer"}],
        },
    )
    assert changed.status_code == 200, changed.text
    dev = TestClient(client.app)
    signed = dev.post("/api/v1/auth/login", json={"username": "dev", "password": "dev-password"})
    assert signed.status_code == 200
    return dev


def find(client: TestClient, **params: Any) -> dict[str, Any]:
    response = client.get("/api/v1/fleet/search", params=params)
    assert response.status_code == 200, response.text
    found: dict[str, Any] = response.json()
    return found


def where(result: dict[str, Any]) -> list[tuple[str, str, str | None, str]]:
    return [(h["cluster_name"], h["kind"], h["namespace"], h["name"]) for h in result["hits"]]


def test_search_finds_a_name_in_every_cluster(
    client: TestClient, fleet: dict[str, FakeCluster]
) -> None:
    result = find(client, q="checkout")
    assert where(result)[:3] == [
        ("production", "Deployment", "shop", "checkout"),
        ("production", "Service", "shop", "checkout"),
        ("staging", "Deployment", "billing", "checkout"),
    ]
    assert ("staging", "ConfigMap", "shop", "checkout-config") in where(result)
    assert ("staging", "Secret", "shop", "checkout-tls") in where(result)
    assert [(c["name"], c["state"]) for c in result["clusters"]] == [
        ("staging", "ok"),
        ("production", "ok"),
    ]
    assert result["truncated"] is False
    hit = result["hits"][0]
    assert (hit["group"], hit["version"], hit["resource"]) == ("apps", "v1", "deployments")
    # Every list was metadata only, whatever the kind.
    for cluster in fleet.values():
        assert cluster.asked and all("PartialObjectMetadataList" in a for _, a in cluster.asked)
    assert "aHVudGVyMg" not in str(result)


def test_search_filters_by_kind_namespace_label_and_cluster(
    client: TestClient, fleet: dict[str, FakeCluster]
) -> None:
    assert {h[1] for h in where(find(client, q="checkout", kind="deployments"))} == {"Deployment"}
    billing = where(find(client, q="checkout", namespace="billing"))
    assert billing == [("staging", "Deployment", "billing", "checkout")]
    # A namespace leaves cluster-wide kinds out: a namespace or node of that name is not in it.
    assert where(find(client, q="shop", namespace="shop", kind="namespace")) == []
    assert ("staging", "Namespace", None, "shop") in where(find(client, q="shop"))
    by_label = where(find(client, label="app=only-staging"))
    assert by_label == [("staging", "Deployment", "shop", "only-staging")]
    one = find(client, q="web", cluster_id=PRODUCTION)
    assert where(one) == [("production", "Deployment", "shop", "web")]
    assert [c["name"] for c in one["clusters"]] == ["production"]


@pytest.mark.parametrize(
    "params",
    [
        {"q": "a"},
        {"q": ""},
        {"q": "web", "kind": "widgets"},
        {"q": "web", "namespace": "../kube-system"},
        {"label": "app=web;rm"},
        {"q": "web", "label": "app in (web)"},
    ],
)
def test_search_refuses_what_it_cannot_ask(
    client: TestClient, fleet: dict[str, FakeCluster], params: dict[str, str]
) -> None:
    assert client.get("/api/v1/fleet/search", params=params).status_code == 422
    assert not any(cluster.asked for cluster in fleet.values())


def test_members_search_only_their_namespaces(
    client: TestClient, fleet: dict[str, FakeCluster]
) -> None:
    dev = member(client, [{"cluster_id": STAGING, "namespaces": ["shop"]}])
    result = find(dev, q="checkout")
    assert {(h[0], h[2]) for h in where(result)} == {("staging", "shop")}
    assert [c["name"] for c in result["clusters"]] == ["staging"]  # production is not theirs
    assert where(find(dev, q="billing")) == []  # the Namespace object is cluster-wide
    assert where(find(dev, q="node")) == []
    assert where(find(dev, q="checkout", namespace="billing")) == []
    assert not fleet["production"].asked
    # Asked namespace by namespace, never across the cluster.
    assert all("/namespaces/shop/" in path for path, _ in fleet["staging"].asked)
    refused = dev.get("/api/v1/fleet/search", params={"q": "web", "cluster_id": PRODUCTION})
    assert refused.status_code == 403


def test_a_broken_cluster_is_reported_and_the_rest_answers(
    client: TestClient, fleet: dict[str, FakeCluster]
) -> None:
    fleet["production"].down = ConnectTimeoutError(None, "https://10.0.0.2:6443", "timed out")
    result = find(client, q="web")
    assert where(result) == [("staging", "Deployment", "shop", "web")]
    states = {c["name"]: c for c in result["clusters"]}
    assert states["staging"]["state"] == "ok"
    assert states["production"]["state"] == "failed"
    assert "unreachable" in states["production"]["error"].lower()


def test_a_slow_cluster_does_not_hold_the_search(
    client: TestClient, fleet: dict[str, FakeCluster], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(search, "CLUSTER_SECONDS", 0.2)
    fleet["production"].delay = 1.0
    result = find(client, q="web")
    assert where(result) == [("staging", "Deployment", "shop", "web")]
    slow = next(c for c in result["clusters"] if c["name"] == "production")
    assert (slow["state"], slow["error"]) == ("failed", fleet_clusters.SLOW)


def test_kinds_a_cluster_refuses_are_skipped_unless_it_refuses_all(
    client: TestClient, fleet: dict[str, FakeCluster]
) -> None:
    fleet["production"].refused = {"secrets", "ingresses"}
    assert find(client, q="web")["clusters"][1]["state"] == "ok"
    search.forget()
    fleet["production"].refused = {kind.resource for kind in search.KINDS}
    refused = find(client, q="web")["clusters"][1]
    assert refused["state"] == "failed" and "Access denied" in refused["error"]


def test_search_says_when_there_is_more(
    client: TestClient, fleet: dict[str, FakeCluster], monkeypatch: pytest.MonkeyPatch
) -> None:
    fleet["staging"].add("pods", *(obj(f"web-{n}") for n in range(30)))
    monkeypatch.setattr(search, "MAX_HITS", 10)
    result = find(client, q="web")
    assert len(result["hits"]) == 10 and result["truncated"] is True
    assert result["hits"][0]["name"] == "web"  # the exact name first
    # A list longer than what is read makes the cluster's answer partial, not complete.
    search.forget()
    fleet["staging"].page = 5
    partial = find(client, q="web")["clusters"][0]
    assert partial["state"] == "partial" and "more than" in partial["error"]


def test_a_search_over_very_many_namespaces_is_cut_and_says_so(
    client: TestClient, fleet: dict[str, FakeCluster], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(search, "MAX_REQUESTS", 10)
    dev = member(client, [{"cluster_id": STAGING, "namespaces": ["shop", "billing"]}])
    answer = find(dev, q="checkout")["clusters"][0]
    assert answer["state"] == "partial" and "Too many namespaces" in answer["error"]
    assert len(fleet["staging"].asked) == 10
    search.forget()
    assert find(dev, q="checkout", kind="Deployment")["clusters"][0]["state"] == "ok"


def test_search_and_labels_parse() -> None:
    assert [k.kind for k in search.kinds_named("StatefulSet")] == ["StatefulSet"]
    assert search.kinds_named(None) == search.KINDS
    assert search.selector(" app=web , tier ") == "app=web,tier"
    assert search.selector("app.kubernetes.io/name=web") == "app.kubernetes.io/name=web"
    with pytest.raises(search.InvalidSearchError):
        search.selector("app=web space")


# Inventory


def addons(workloads: list[tuple[str, str]], crds: dict[str, dict[str, str]] | None = None) -> Any:
    listed = [inventory.Workload("system", name, [image], {}) for name, image in workloads]
    return {a.id: a for a in inventory.detect(listed, crds or {})}


def test_addons_are_recognised_by_image_with_the_tag_as_version() -> None:
    found = addons(
        [
            (
                "ingress-nginx-controller",
                "registry.k8s.io/ingress-nginx/controller:v1.11.3@sha256:ab",
            ),
            ("cert-manager", "quay.io/jetstack/cert-manager-controller:v1.16.2"),
            ("metrics-server", "registry.k8s.io/metrics-server/metrics-server@sha256:abcdef"),
            ("kindnet", "docker.io/kindest/kindnetd:v20241108-5c6d2daf"),
            ("coredns", "registry.k8s.io/coredns/coredns:v1.11.3"),
            ("prometheus", "quay.io/prometheus/prometheus:latest"),
            ("my-traefik-dashboard", "registry.example/team/dashboard:3.1"),  # a name is not proof
            ("argocd-server", "quay.io/argoproj/argocd:v2.13.1"),
            ("argocd-repo-server", "quay.io/argoproj/argocd:v2.13.1"),
        ]
    )
    assert (
        found["ingress-nginx"].versions == ["v1.11.3"] and found["ingress-nginx"].slot == "ingress"
    )
    assert found["ingress-nginx"].where == "system/ingress-nginx-controller"
    assert found["cert-manager"].versions == ["v1.16.2"]
    assert found["metrics-server"].versions == []  # a digest alone is not a version
    assert found["prometheus"].versions == []  # neither is "latest"
    assert found["kindnet"].slot == "network"
    assert found["argo-cd"].versions == ["v2.13.1"]
    assert "traefik" not in found and "flux" not in found


def test_addons_known_only_by_their_definitions_say_so() -> None:
    found = addons(
        [],
        {
            "certificates.cert-manager.io": {},
            "gateways.gateway.networking.k8s.io": {
                "gateway.networking.k8s.io/bundle-version": "v1.2.0"
            },
        },
    )
    assert found["cert-manager"].versions == [] and "no workload" in found["cert-manager"].note
    assert found["gateway-api"].versions == ["v1.2.0"] and found["gateway-api"].note is None


def test_flux_reports_its_own_version_not_the_controllers() -> None:
    flux = inventory.Workload(
        "flux-system",
        "source-controller",
        ["ghcr.io/fluxcd/source-controller:v1.4.1"],
        {"app.kubernetes.io/version": "v2.4.0"},
    )
    assert inventory.detect([flux], {})[0].versions == ["v2.4.0"]
    # Installed without that label, all that is known is the version of one of its parts.
    plain = flux._replace(labels={})
    assert inventory.detect([plain], {})[0].versions == ["source-controller v1.4.1"]


def test_where_a_cluster_runs_comes_from_what_it_says() -> None:
    assert inventory.provider("v1.31.2-gke.1000", [], None) == "GKE"
    assert inventory.provider("v1.30.4-eks-a737599", [], "aws:///eu-west-1a/i-0") == "EKS"
    assert inventory.provider("v1.31.2", [{"kubernetes.azure.com/cluster": "x"}], None) == "AKS"
    assert inventory.provider("v1.31.2", [{}], "kind://docker/kq/node") == "kind"
    assert inventory.provider("v1.31.2", [{}], None) is None
    assert inventory.image_version("registry:5000/team/app") is None
    assert inventory.image_version("registry:5000/team/app:1.2.3-alpine") == "1.2.3-alpine"


def system(cluster: FakeCluster, *images: tuple[str, str]) -> None:
    for kind in ("deployments", "daemonsets", "statefulsets"):
        cluster.objects.setdefault(kind, [])
    cluster.add(
        "deployments", *(workload(n, image, namespace="kube-system") for n, image in images)
    )


def test_inventory_lists_each_cluster_with_its_addons(
    client: TestClient, fleet: dict[str, FakeCluster]
) -> None:
    system(fleet["staging"], ("cert-manager", "quay.io/jetstack/cert-manager-controller:v1.16.2"))
    system(
        fleet["production"], ("cert-manager", "quay.io/jetstack/cert-manager-controller:v1.14.5")
    )
    fleet["production"].add("nodes", node("node-2", ready=False))
    fleet["staging"].objects["customresourcedefinitions"] = []
    fleet["production"].objects["customresourcedefinitions"] = []
    found = client.get("/api/v1/fleet/inventory").json()
    assert [s["id"] for s in found["slots"]][:3] == ["ingress", "network", "cert-manager"]
    staging, production = found["clusters"]
    assert (staging["name"], staging["version"], staging["provider"]) == (
        "staging",
        "v1.31.2",
        "kind",
    )
    assert (staging["nodes"], staging["nodes_ready"], staging["method"]) == (1, 1, "upload")
    assert (production["nodes"], production["nodes_ready"]) == (2, 1)
    assert staging["complete"] is True
    assert [(a["id"], a["versions"]) for a in staging["addons"]] == [("cert-manager", ["v1.16.2"])]
    assert production["addons"][0]["versions"] == ["v1.14.5"]
    # No Secret and no ConfigMap is part of it, and workloads come as tables, not in full.
    paths = {path for path, _ in fleet["staging"].asked}
    assert not any("secrets" in p or "configmaps" in p for p in paths)
    assert all("as=Table" in accept for path, accept in fleet["staging"].asked if "/apps/" in path)

    asked = len(fleet["staging"].asked)
    client.get("/api/v1/fleet/inventory")
    assert len(fleet["staging"].asked) == asked  # kept for a minute
    client.get("/api/v1/fleet/inventory", params={"fresh": True})
    assert len(fleet["staging"].asked) > asked


def test_inventory_is_honest_about_what_it_could_not_read(
    client: TestClient, fleet: dict[str, FakeCluster], monkeypatch: pytest.MonkeyPatch
) -> None:
    system(fleet["staging"])
    fleet["staging"].refused = {"daemonsets"}
    fleet["production"].down = ConnectTimeoutError(None, "https://10.0.0.2:6443", "timed out")
    staging, production = client.get("/api/v1/fleet/inventory").json()["clusters"]
    # A list was refused: an add-on that is not listed is "not known", never "not found".
    assert staging["complete"] is False and staging["addons"] == []
    assert "Access denied" in staging["error"]
    assert production["addons"] is None and production["nodes"] is None
    assert production["complete"] is False and production["error"]

    # More workloads than are read: what is missing from the list is not known either.
    fleet["staging"].refused = set()
    fleet["staging"].add("deployments", workload("a"), workload("b"))
    fleet["staging"].page = 1
    cut = client.get("/api/v1/fleet/inventory", params={"fresh": True}).json()["clusters"][0]
    assert cut["complete"] is False and "more than" in cut["error"]
    fleet["staging"].page = 0

    async def offline(self: ClusterRegistry, cluster_id: str) -> ClusterStatus:
        return ClusterStatus(reachable=False, error="Cluster unreachable. Check the VPN")

    monkeypatch.setattr(ClusterRegistry, "check", offline)
    rows = client.get("/api/v1/fleet/inventory", params={"fresh": True}).json()["clusters"]
    assert [(r["reachable"], r["error"]) for r in rows] == [
        (False, "Cluster unreachable. Check the VPN")
    ] * 2


def test_members_of_some_namespaces_get_no_nodes_or_addons(
    client: TestClient, fleet: dict[str, FakeCluster]
) -> None:
    system(fleet["staging"], ("cert-manager", "quay.io/jetstack/cert-manager-controller:v1.16.2"))
    dev = member(client, [{"cluster_id": STAGING, "namespaces": ["shop"]}])
    rows = dev.get("/api/v1/fleet/inventory").json()["clusters"]
    assert len(rows) == 1
    assert (rows[0]["limited"], rows[0]["version"]) == (True, "v1.31.2")
    assert rows[0]["addons"] is None and rows[0]["nodes"] is None and rows[0]["provider"] is None
    assert not fleet["staging"].asked and not fleet["production"].asked


# Compare


def differ(client: TestClient, **params: Any) -> dict[str, Any]:
    query = {"left": STAGING, "right": PRODUCTION, "namespace": "shop", **params}
    response = client.get("/api/v1/fleet/compare", params=query)
    assert response.status_code == 200, response.text
    found: dict[str, Any] = response.json()
    return found


def lines(comparison: dict[str, Any], kind: str, name: str) -> dict[str, dict[str, Any]]:
    found = next(o for o in comparison["objects"] if (o["kind"], o["name"]) == (kind, name))
    return {d["what"]: d for d in found["differences"]}


def test_a_namespace_is_compared_between_two_clusters(
    client: TestClient, fleet: dict[str, FakeCluster]
) -> None:
    found = differ(client)
    assert (found["left"]["cluster_name"], found["right"]["cluster_name"]) == (
        "staging",
        "production",
    )
    states = {(o["kind"], o["name"]): o["state"] for o in found["objects"]}
    assert states == {
        ("Deployment", "checkout"): "different",
        ("Deployment", "web"): "same",
        ("Deployment", "only-staging"): "only_left",
        ("ConfigMap", "checkout-config"): "different",
        ("Secret", "keys"): "same",
        ("Secret", "registry-login"): "only_left",
        ("Secret", "checkout-tls"): "only_left",
        ("Service", "checkout"): "different",
    }
    assert (found["different"], found["same"], found["only_left"], found["only_right"]) == (
        3,
        2,
        3,
        0,
    )
    assert [o["state"] for o in found["objects"]][:3] == ["different"] * 3  # what differs first

    checkout = lines(found, "Deployment", "checkout")
    assert (checkout["Image of app"]["left"], checkout["Image of app"]["right"]) == (
        "registry.example/shop/checkout:2.0.0",
        "registry.example/shop/checkout:1.9.3",
    )
    assert (checkout["Replicas"]["left"], checkout["Replicas"]["right"]) == ("1", "4")
    assert (checkout["LOG_LEVEL in app"]["left"], checkout["LOG_LEVEL in app"]["right"]) == (
        "debug",
        "info",
    )
    # The connection string differs and is not shown; the pull secret is on one side only.
    url = checkout["DATABASE_URL in app"]
    assert (url["left"], url["right"], url["hidden"]) == (None, None, True)
    assert checkout["Image pull secrets"]["only"] == "left"
    assert "API_KEY in app" not in checkout  # the same reference on both sides
    # Status, managedFields, uids and the hash label never count: "web" is the same.
    assert not any("pod-template-hash" in what for what in checkout)

    config = lines(found, "ConfigMap", "checkout-config")
    assert (config["Key TIMEOUT"]["left"], config["Key TIMEOUT"]["right"]) == ("30", "5")
    assert (config["Key FLAGS"]["only"], config["Key FLAGS"]["left"]) == ("left", "a,b")
    assert config["Key REGION"]["only"] == "right"
    password = config["Key DB_PASSWORD"]
    assert (password["left"], password["right"], password["hidden"]) == (None, None, True)
    assert lines(found, "Service", "checkout")["Type"]["right"] == "LoadBalancer"

    text = str(found)
    assert "hunter2" not in text and "aHVudGVyMg" not in text and "other-one" not in text
    assert "sh.helm.release" not in text and "kube-root-ca.crt" not in text
    for cluster in fleet.values():
        assert all("Metadata" in accept for path, accept in cluster.asked if "secrets" in path)


def test_one_workload_is_compared_with_what_it_reads(
    client: TestClient, fleet: dict[str, FakeCluster]
) -> None:
    found = differ(client, kind="Deployment", name="checkout")
    states = {(o["kind"], o["name"]): o["state"] for o in found["objects"]}
    assert states == {
        ("Deployment", "checkout"): "different",
        ("ConfigMap", "checkout-config"): "different",
        ("Secret", "keys"): "same",
        # Production's pods do not ask for it, and it is not there: said all the same.
        ("Secret", "registry-login"): "only_left",
    }
    paths = {path for path, _ in fleet["staging"].asked}
    assert "/api/v1/namespaces/shop/secrets/keys" in paths
    assert not any(path.endswith("/services") for path in paths)  # only what was asked for

    missing = differ(client, kind="deployment", name="only-staging")
    assert [(o["name"], o["state"]) for o in missing["objects"]] == [("only-staging", "only_left")]
    assert differ(client, kind="Deployment", name="nowhere")["objects"] == []


def test_a_kind_that_cannot_be_read_is_said_not_called_missing(
    client: TestClient, fleet: dict[str, FakeCluster]
) -> None:
    fleet["production"].refused = {"services", "secrets"}
    found = differ(client)
    assert not any(o["kind"] in ("Service", "Secret") for o in found["objects"])
    assert found["notes"] == [
        "Secrets could not be read in production, so they are not compared",
        "Services could not be read in production, so they are not compared",
    ]
    # The same for a list that did not answer in time: the rest is still compared.
    fleet["production"].refused = set()
    fleet["production"].silent = {"configmaps"}
    slow = differ(client)
    assert slow["notes"] == ["ConfigMaps could not be read in production, so they are not compared"]
    assert slow["different"] == 2 and not any(o["kind"] == "ConfigMap" for o in slow["objects"])
    fleet["production"].silent = set()
    fleet["production"].down = ConnectTimeoutError(None, "https://10.0.0.2:6443", "timed out")
    broken = client.get(
        "/api/v1/fleet/compare", params={"left": STAGING, "right": PRODUCTION, "namespace": "shop"}
    )
    assert broken.status_code == 502 and "Could not compare" in broken.json()["detail"]


def test_two_namespaces_of_one_cluster_compare_too(
    client: TestClient, fleet: dict[str, FakeCluster]
) -> None:
    found = differ(client, right=STAGING, right_namespace="billing")
    assert (found["left"]["namespace"], found["right"]["namespace"]) == ("shop", "billing")
    assert lines(found, "Deployment", "checkout")["Replicas"]["right"] == "2"


def test_compare_checks_access_on_both_sides(
    client: TestClient, fleet: dict[str, FakeCluster]
) -> None:
    dev = member(
        client,
        [
            {"cluster_id": STAGING, "namespaces": ["shop"]},
            {"cluster_id": PRODUCTION, "namespaces": ["billing"]},
        ],
    )
    params = {"left": STAGING, "right": PRODUCTION, "namespace": "shop"}
    assert dev.get("/api/v1/fleet/compare", params=params).status_code == 403
    assert not fleet["staging"].asked and not fleet["production"].asked
    allowed = dev.get("/api/v1/fleet/compare", params={**params, "right_namespace": "billing"})
    assert allowed.status_code == 200
    assert {o["state"] for o in allowed.json()["objects"]} == {"only_left"}


def test_compare_shows_a_reader_no_more_of_a_configmap_than_cluster_manager(
    client: TestClient, fleet: dict[str, FakeCluster], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review B, S3. A viewer of the namespace opens the whole ConfigMap in Cluster Manager, so
    the short values compare shows are a part of what they may read; the secret-looking one is
    held back here all the same."""
    monkeypatch.setattr(manager_resources, "request", compare.request)  # the same fake clusters
    dev = member(client, [{"cluster_id": STAGING}, {"cluster_id": PRODUCTION}])
    where = {"cluster_id": STAGING, "namespace": "shop"}
    opened = dev.get(
        "/api/v1/manager/object",
        params={**where, "version": "v1", "resource": "configmaps", "name": "checkout-config"},
    )
    assert opened.status_code == 200, opened.text
    in_manager = opened.json()["object"]["data"]
    assert in_manager == {"TIMEOUT": "30", "FLAGS": "a,b", "DB_PASSWORD": "one"}
    compared = dev.get(
        "/api/v1/fleet/compare", params={"left": STAGING, "right": PRODUCTION, "namespace": "shop"}
    )
    assert compared.status_code == 200
    config = lines(compared.json(), "ConfigMap", "checkout-config")
    shown = {d["left"] for d in config.values() if d["left"] is not None}
    assert shown and shown <= set(in_manager.values()) - {"one"}
    # Someone who may not read the namespace gets neither.
    project = client.get("/api/v1/projects").json()[0]
    user_id = next(
        u["id"] for u in client.get("/api/v1/users").json()["users"] if u["username"] == "dev"
    )
    narrowed = client.put(
        f"/api/v1/projects/{project['id']}",
        json={
            "name": "Shop",
            "scopes": [
                {"cluster_id": STAGING, "namespaces": ["billing"]},
                {"cluster_id": PRODUCTION},
            ],
            "members": [{"user_id": user_id, "role": "viewer"}],
        },
    )
    assert narrowed.status_code == 200, narrowed.text
    config_map = {**where, "version": "v1", "resource": "configmaps", "name": "checkout-config"}
    assert dev.get("/api/v1/manager/object", params=config_map).status_code == 403
    sides = {"left": STAGING, "right": PRODUCTION, "namespace": "shop"}
    assert dev.get("/api/v1/fleet/compare", params=sides).status_code == 403


@pytest.mark.parametrize(
    "params",
    [
        {"right": STAGING},  # the same namespace of the same cluster
        {"kind": "Deployment"},
        {"name": "checkout"},
        {"kind": "Service", "name": "checkout"},
        {"kind": "Deployment", "name": "../secrets/keys"},
        {"namespace": "Shop!"},
        {"namespace": " "},  # never the whole cluster
    ],
)
def test_compare_refuses_what_makes_no_sense(
    client: TestClient, fleet: dict[str, FakeCluster], params: dict[str, str]
) -> None:
    query = {"left": STAGING, "right": PRODUCTION, "namespace": "shop", **params}
    assert client.get("/api/v1/fleet/compare", params=query).status_code == 422
    assert not any(cluster.asked for cluster in fleet.values())
    unknown = client.get("/api/v1/fleet/compare", params={**query, "left": "upload:gone/gone"})
    assert unknown.status_code in (404, 422)


def test_long_and_multiline_values_are_said_to_differ_without_being_shown() -> None:
    left = obj("app", data={"app.yaml": "a: 1\nb: 2\n", "URL": "https://a.example"})
    right = obj("app", data={"app.yaml": "a: 1\nb: 3\n", "URL": "https://b.example"})
    found = {d.what: d for d in compare._differences("ConfigMap", left, right)}
    assert (found["Key app.yaml"].left, found["Key app.yaml"].hidden) == (None, False)
    assert (found["Key URL"].left, found["Key URL"].right) == (
        "https://a.example",
        "https://b.example",
    )


def test_ingress_and_autoscaler_settings_are_compared() -> None:
    def ingress(host: str) -> dict[str, Any]:
        backend = {"service": {"name": "web", "port": {"number": 80}}}
        rule = {"host": host, "http": {"paths": [{"path": "/", "backend": backend}]}}
        return obj("web", spec={"ingressClassName": "nginx", "rules": [rule]})

    routes = compare._differences("Ingress", ingress("staging.example"), ingress("shop.example"))
    assert [(d.what, d.only) for d in routes] == [
        ("Route shop.example/", "right"),
        ("Route staging.example/", "left"),
    ]

    def autoscaler(most: int, percent: int) -> dict[str, Any]:
        goal = {"type": "Utilization", "averageUtilization": percent}
        metric = {"type": "Resource", "resource": {"name": "cpu", "target": goal}}
        return obj("web", spec={"minReplicas": 2, "maxReplicas": most, "metrics": [metric]})

    bounds = compare._differences("HorizontalPodAutoscaler", autoscaler(4, 70), autoscaler(10, 60))
    assert [(d.what, d.left, d.right) for d in bounds] == [
        ("Maximum replicas", "4", "10"),
        ("Target cpu", "70%", "60%"),
    ]


def test_searches_at_the_same_moment_read_each_list_once(
    client: TestClient, fleet: dict[str, FakeCluster]
) -> None:
    fleet["staging"].delay = fleet["production"].delay = 0.05
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(lambda q: find(client, q=q), ["web", "check", "checkout", "only"]))
    assert all(c["state"] == "ok" for r in results for c in r["clusters"])
    paths = [path for path, _ in fleet["staging"].asked]
    assert len(paths) == len(set(paths)) == len(search.KINDS)
    # A list that failed is not asked again for a few seconds either.
    search.forget()
    fleet["staging"].asked.clear()
    fleet["staging"].silent = {"pods"}
    assert find(client, q="web")["clusters"][0]["state"] == "partial"
    find(client, q="web")
    assert [p for p, _ in fleet["staging"].asked].count("/api/v1/pods") == 1


# --- Nobody keeps the fleet busy alone (review B, L9) --------------------------------------------


def test_reading_again_on_demand_is_limited_per_person(
    client: TestClient, fleet: dict[str, FakeCluster]
) -> None:
    def reads(params: dict[str, Any]) -> int:
        before = len(fleet["staging"].asked)
        assert client.get("/api/v1/fleet/inventory", params=params).status_code == 200
        return len(fleet["staging"].asked) - before

    for _ in range(fleet_api.fresh_reads.limit):
        assert reads({"fresh": True}) > 0
    assert reads({"fresh": True}) == 0  # the answer from a moment ago, not another read
    # The same count holds for a cluster's health, and each person has their own.
    assert fleet_api._fresh("someone-else", True)
    assert not fleet_api._fresh("someone-else", False)


def test_one_persons_questions_take_turns_and_only_a_few_wait() -> None:
    most = fleet_clusters.PER_USER + fleet_clusters.WAITING

    async def run() -> tuple[int, int, bool]:
        running = 0
        seen = 0
        release = asyncio.Event()

        async def ask(user: str) -> None:
            nonlocal running, seen
            async with fleet_clusters.turn(user):
                running += 1
                seen = max(seen, running)
                await release.wait()
                running -= 1

        asked = [asyncio.create_task(ask("dev")) for _ in range(most)]
        await asyncio.sleep(0.01)
        with pytest.raises(fleet_clusters.BusyError):
            async with fleet_clusters.turn("dev"):
                pass
        async with fleet_clusters.turn("someone-else"):  # not held up by them
            pass
        at_once = running
        release.set()
        await asyncio.gather(*asked)
        return at_once, seen, "dev" in fleet_clusters._lines

    assert asyncio.run(run()) == (fleet_clusters.PER_USER, fleet_clusters.PER_USER, False)


def test_a_person_past_their_turns_is_told_to_wait(
    client: TestClient, fleet: dict[str, FakeCluster], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(fleet_clusters, "PER_USER", 1)
    monkeypatch.setattr(fleet_clusters, "WAITING", 0)
    fleet["staging"].delay = fleet["production"].delay = 0.3
    with ThreadPoolExecutor(max_workers=3) as pool:
        codes = sorted(
            pool.map(
                lambda q: client.get("/api/v1/fleet/search", params={"q": q}).status_code,
                ["web", "check", "only"],
            )
        )
    assert codes[0] == 200 and codes[-1] == 429
    assert find(client, q="web")["clusters"]  # and it is over when they are done


def test_fleet_questions_wait_in_their_own_threads() -> None:
    names: list[str] = []

    def work(cluster: Any, api: Any, deadline: fleet_clusters.Deadline) -> str:
        names.append(threading.current_thread().name)
        return str(cluster.id)

    registry: Any = SimpleNamespace(api_client=lambda cluster_id: None)
    clusters: Any = [SimpleNamespace(id=str(n), info=SimpleNamespace(login=None)) for n in range(3)]
    answers = asyncio.run(
        fleet_clusters.ask_each(registry, clusters, 5, work, lambda cluster, error: error)
    )
    assert answers == ["0", "1", "2"]
    assert len(names) == 3 and all(name.startswith("fleet") for name in names)


def test_one_person_cannot_hold_every_fleet_thread() -> None:
    """Third review, N11: two questions of eight clusters each were all sixteen threads."""
    each = fleet_clusters.THREADS_EACH
    assert each * 2 < fleet_clusters.THREADS
    release = threading.Event()
    lock = threading.Lock()
    running: dict[str, int] = {"dev": 0, "ops": 0}
    most: dict[str, int] = {"dev": 0, "ops": 0}

    def work(who: str) -> str:
        with lock:
            running[who] += 1
            most[who] = max(most[who], running[who])
        release.wait(5)
        with lock:
            running[who] -= 1
        return who

    async def question(who: str, clusters: int) -> list[str]:
        async with fleet_clusters.turn(who):
            return list(
                await asyncio.gather(
                    *(fleet_clusters.in_thread(lambda: work(who)) for _ in range(clusters))
                )
            )

    async def run() -> tuple[dict[str, int], int, bool]:
        asked = [asyncio.create_task(question("dev", 8)) for _ in range(2)]
        await asyncio.sleep(0.2)
        held = dict(running)
        # Somebody else still gets threads while dev's sixteen reads are open.
        other = asyncio.create_task(question("ops", 2))
        await asyncio.sleep(0.2)
        held["ops"] = running["ops"]
        # A question that stops waiting does not free its threads: they are still at work.
        gone = asyncio.create_task(question("dev", 1))
        await asyncio.sleep(0.05)
        gone.cancel()
        still = fleet_clusters._lines["dev"].working
        release.set()
        answers = await asyncio.gather(*asked, other)
        await asyncio.sleep(0.05)  # the places are given back on the loop
        return held, still, "dev" in fleet_clusters._lines or len(answers[0]) != 8

    held, still, left = asyncio.run(run())
    assert held == {"dev": each, "ops": 2} and still == each
    assert most == {"dev": each, "ops": 2} and left is False


def test_a_fleet_question_over_the_api_counts_against_its_asker(
    client: TestClient, fleet: dict[str, FakeCluster], monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[Any] = []
    real = fleet_clusters.in_thread

    async def watched(work: Any) -> Any:
        seen.append(fleet_clusters._asking.get())
        return await real(work)

    monkeypatch.setattr(fleet_clusters, "in_thread", watched)
    assert find(client, q="web")["clusters"]
    assert len(seen) >= 2 and all(line is not None and line.user_id for line in seen)
    assert len({line.user_id for line in seen}) == 1
