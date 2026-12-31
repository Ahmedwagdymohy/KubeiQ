"""Upgrade Advisor (ADR 0044): removed APIs, add-ons, node skew, support windows."""

from datetime import date
from typing import Any

import pytest
from fastapi.testclient import TestClient
from kubernetes.client.exceptions import ApiException

from kubeiq.clusters import kube
from kubeiq.products.upgrades import data, scan
from kubeiq.products.upgrades.models import UpgradeReport


def managed(manager: str, api_version: str) -> dict[str, Any]:
    return {"manager": manager, "apiVersion": api_version, "time": "2024-03-01T10:00:00Z"}


def obj(
    name: str, namespace: str | None, *fields: dict[str, Any], applied: str | None = None
) -> dict[str, Any]:
    metadata: dict[str, Any] = {"name": name, "managedFields": list(fields)}
    if namespace:
        metadata["namespace"] = namespace
    if applied:
        metadata["annotations"] = {scan.LAST_APPLIED: applied}
    return {"metadata": metadata}


class Cluster:
    """Answers ``kube.request`` from a dict of resource -> objects, and remembers the asks."""

    def __init__(
        self, objects: dict[str, list[dict[str, Any]]], refuse: dict[str, int] | None = None
    ) -> None:
        self.objects, self.refuse = objects, refuse or {}
        self.asked: list[tuple[str, str]] = []

    def request(self, api: Any, method: str, path: str, **kw: Any) -> Any:
        self.asked.append((path, kw.get("accept", "")))
        assert method == "GET"
        resource = path.rsplit("/", 1)[-1]
        if resource in self.refuse:
            raise ApiException(status=self.refuse[resource])
        if path == "/metrics":
            return self.objects.get("metrics", "")
        if path.startswith("/apis/") and path.count("/") == 2:
            return {"preferredVersion": {"version": "v1"}}
        return {"items": self.objects.get(resource, []), "metadata": {}}


@pytest.fixture
def cluster(monkeypatch: pytest.MonkeyPatch) -> Cluster:
    fake = Cluster(
        {
            "poddisruptionbudgets": [
                obj(
                    "web",
                    "shop",
                    managed("helm", "policy/v1beta1"),
                    managed("kube-controller-manager", "policy/v1"),
                ),
                obj("api", "shop", managed("helm", "policy/v1")),
            ],
            "cronjobs": [
                obj(
                    "report",
                    "ops",
                    managed("kubectl-client-side-apply", "batch/v1"),
                    applied='{"apiVersion":"batch/v1beta1","kind":"CronJob"}',
                )
            ],
            "flowschemas": [
                obj(
                    "tenant",
                    None,
                    managed("argocd-controller", "flowcontrol.apiserver.k8s.io/v1beta3"),
                )
            ],
            "ingresses": [obj("old", "shop", managed("OpenAPI-Generator", "extensions/v1beta1"))],
        }
    )
    monkeypatch.setattr(kube, "request", fake.request)
    scan._preferred_cache.clear()
    return fake


def test_objects_whose_writers_use_a_removed_version_are_found(cluster: Cluster) -> None:
    findings, unknown, scanned, truncated = scan.api_findings(object(), (1, 31), (1, 32))
    assert unknown == [] and not truncated and scanned == 5
    found = {(f.kind, f.name): f for f in findings}
    assert set(found) == {
        ("PodDisruptionBudget", "web"),
        ("CronJob", "report"),
        ("FlowSchema", "tenant"),
    }

    pdb = found[("PodDisruptionBudget", "web")]
    assert (pdb.level, pdb.removed_in, pdb.replacement) == ("blocker", "1.25", "policy/v1")
    assert [w.manager for w in pdb.writers] == ["helm"]
    assert pdb.advice.startswith("helm wrote it with policy/v1beta1. Update the chart")
    assert pdb.command == "kubectl get poddisruptionbudgets.policy web -n shop -o yaml"

    cron = found[("CronJob", "report")]
    assert cron.writers[0].manager == "kubectl apply (last applied)"
    assert "Change the manifest in its source to batch/v1" in cron.advice

    flow = found[("FlowSchema", "tenant")]
    assert flow.namespace is None and flow.level == "blocker" and flow.removed_in == "1.32"


def test_a_removal_after_the_target_is_a_warning_not_a_blocker(cluster: Cluster) -> None:
    findings, *_ = scan.api_findings(object(), (1, 30), (1, 31))
    assert {f.name: f.level for f in findings}["tenant"] == "warning"


def test_only_metadata_is_asked_for(cluster: Cluster) -> None:
    scan.api_findings(object(), (1, 31), (1, 32))
    lists = [(path, accept) for path, accept in cluster.asked if path.count("/") > 2]
    assert lists and all(accept == kube.METADATA_LIST for _, accept in lists)
    assert not any("secrets" in path for path, _ in cluster.asked)


def test_what_cannot_be_listed_is_said_and_a_missing_kind_is_not_an_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = Cluster({}, refuse={"clusterroles": 403, "flowschemas": 404})
    monkeypatch.setattr(kube, "request", fake.request)
    scan._preferred_cache.clear()
    _, unknown, _, _ = scan.api_findings(object(), (1, 31), (1, 32))
    assert [(u.what, u.why) for u in unknown] == [
        ("ClusterRole objects", "KubeiQ is not allowed to list them")
    ]


def counted(group: str, version: str, resource: str, removed: str, sub: str = "") -> str:
    labels = (
        f'group="{group}",removed_release="{removed}",resource="{resource}",'
        f'subresource="{sub}",version="{version}"'
    )
    return f"apiserver_requested_deprecated_apis{{{labels}}} 1"


METRICS = "\n".join(
    [
        "# HELP apiserver_requested_deprecated_apis [STABLE] Gauge of deprecated APIs",
        counted("policy", "v1beta1", "poddisruptionbudgets", "1.25"),
        counted("policy", "v1beta1", "poddisruptionbudgets", "1.25", "status"),
        counted("", "v1", "endpoints", ""),
        counted("example.io", "v1alpha1", "widgets", "1.40"),
        'apiserver_request_total{code="200"} 9131',
    ]
)


def test_calls_to_deprecated_apis_are_read_from_the_api_server_s_counter() -> None:
    calls = scan.parse_api_calls(METRICS, (1, 32))
    assert [(c.api_version, c.resource, c.level, c.removed_in) for c in calls] == [
        ("policy/v1beta1", "poddisruptionbudgets", "blocker", "1.25"),
        ("example.io/v1alpha1", "widgets", "warning", "1.40"),
        ("v1", "endpoints", "warning", None),
    ]
    assert calls[0].replacement == "policy/v1"
    assert calls[2].replacement == "discovery.k8s.io/v1 EndpointSlice"


def test_no_access_to_the_counter_is_said_with_what_to_allow(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def refuse(*_: Any, **__: Any) -> Any:
        raise ApiException(status=403)

    monkeypatch.setattr(kube, "request", refuse)
    calls, unknown = scan.api_calls(object(), (1, 32))
    assert calls == [] and unknown is not None and "/metrics" in unknown.why


def test_addons_are_judged_only_by_rules_kubeiq_has() -> None:
    images = [
        (
            "Deployment/ingress-nginx/ingress-nginx-controller",
            "registry.k8s.io/ingress-nginx/controller:v1.11.3@sha256:abc",
        ),
        (
            "Deployment/kube-system/cluster-autoscaler",
            "registry.k8s.io/autoscaling/cluster-autoscaler:v1.30.2",
        ),
        ("DaemonSet/kube-system/kube-proxy", "registry.k8s.io/kube-proxy:v1.28.9"),
        (
            "Deployment/kube-system/metrics-server",
            "registry.k8s.io/metrics-server/metrics-server:v0.7.2",
        ),
        (
            "Deployment/cert-manager/cert-manager",
            "quay.io/jetstack/cert-manager-controller:v1.14.4",
        ),
        ("Deployment/shop/web", "nginx:1.27"),
        ("Deployment/argocd/server", "quay.io/argoproj/argocd:latest"),
    ]
    found = {f.id: f for f in scan.addon_findings(images, (1, 31), (1, 32))}
    assert set(found) == {
        "ingress-nginx",
        "cluster-autoscaler",
        "kube-proxy",
        "metrics-server",
        "cert-manager",
        "argo-cd",
    }
    assert found["ingress-nginx"].level == "warning" and "retired" in found["ingress-nginx"].summary
    assert found["ingress-nginx"].version == "1.11"
    assert (
        found["cluster-autoscaler"].level == "warning"
        and "needs 1.32.x" in found["cluster-autoscaler"].summary
    )
    assert (
        found["kube-proxy"].level == "blocker"
        and "4 minor versions behind" in found["kube-proxy"].summary
    )
    assert found["metrics-server"].level == "ok"
    # No rule, so no verdict: the page links to the project's own table.
    assert found["cert-manager"].level == "info" and "no rule" in found["cert-manager"].summary
    assert found["cert-manager"].link.startswith("https://cert-manager.io/")
    assert found["argo-cd"].version is None and found["argo-cd"].level == "info"


@pytest.mark.parametrize(
    ("image", "version"),
    [
        ("registry.k8s.io/kube-proxy:v1.31.4", (1, 31)),
        ("localhost:5000/team/app:2.4", (2, 4)),
        ("quay.io/x/y@sha256:abcdef", None),
        ("ghcr.io/x/y:v1.2.3-eksbuild.1@sha256:abc", (1, 2)),
        ("nginx", None),
        ("nginx:stable", None),
    ],
)
def test_the_version_is_read_from_the_tag_never_from_the_registry_port(
    image: str, version: tuple[int, int] | None
) -> None:
    assert scan.image_version(image) == version


def test_kubelets_too_far_behind_the_target_block_the_upgrade() -> None:
    kubelets = {"a": "v1.31.2", "b": "v1.29.0", "c": "v1.28.5", "d": "v1.32.0", "e": "weird"}
    found = scan.node_findings(kubelets, (1, 31), (1, 32))
    assert [(f.level, f.nodes) for f in found] == [
        ("blocker", ["c"]),
        ("blocker", ["d"]),
        ("info", ["e"]),
    ]
    assert "more than 3 minor versions behind Kubernetes 1.32" in found[0].summary
    fine = scan.node_findings({"a": "v1.31.2", "b": "v1.30.1"}, (1, 31), (1, 32))
    assert [f.level for f in fine] == ["ok"] and "1 on 1.30, 1 on 1.31" in fine[0].summary
    # Before 1.28 the allowed skew was two.
    assert scan.node_findings({"a": "v1.24.0"}, (1, 26), (1, 27))[0].level == "blocker"


def test_the_provider_is_read_from_the_cluster_itself() -> None:
    assert scan.provider_of("v1.31.4-eks-2d5f260", []).id == "eks"  # type: ignore[union-attr]
    assert scan.provider_of("v1.31.4-gke.1183000", []).id == "gke"  # type: ignore[union-attr]
    aks = "azure:///subscriptions/x/resourceGroups/mc_rg_c_westeurope/providers/Microsoft.Compute/virtualMachineScaleSets/aks-nodepool1-123-vmss/virtualMachines/0"
    assert scan.provider_of("v1.31.4", [aks]).id == "aks"  # type: ignore[union-attr]
    assert scan.provider_of("v1.31.4", ["kind://docker/kq/kq-control-plane"]) is None


def test_support_says_what_staying_behind_costs_and_never_guesses_a_date() -> None:
    eks = next(p for p in data.PROVIDERS if p.id == "eks")
    standard = scan.support_of(eks, (1, 32), date(2026, 1, 10))
    assert standard.level == "ok" and standard.standard_until == "2026-03-23"
    soon = scan.support_of(eks, (1, 32), date(2026, 3, 1))
    assert soon.level == "warning" and "in 22 days" in soon.summary
    extended = scan.support_of(eks, (1, 31), date(2026, 3, 1))
    assert extended.level == "warning" and extended.extra_per_month == 365
    assert "about $365 more per month" in extended.summary
    over = scan.support_of(eks, (1, 29), date(2026, 6, 1))
    assert over.level == "blocker" and "ended on 2026-03-23" in over.summary
    old = scan.support_of(eks, (1, 24), date(2026, 6, 1))
    assert old.level == "blocker" and "past standard support" in old.summary
    # A version after the calendar: no date, no cost, a link.
    new = scan.support_of(eks, (1, 37), date(2026, 12, 31))
    assert new.level == "info" and new.standard_until is None and new.extra_per_month is None
    assert "not in KubeiQ's calendar" in new.summary and new.link
    assert scan.support_of(None, (1, 31), date(2026, 1, 1)).provider is None


def test_the_tables_are_consistent() -> None:
    for removed in data.REMOVED_APIS:
        assert removed.removed_in <= data.APIS_COVER
        assert removed.replacement or removed.note
        assert removed.replacement != removed.api_version
    ids = [a.id for a in data.ADDONS]
    assert len(ids) == len(set(ids))
    for addon in data.ADDONS:
        assert addon.link.startswith("https://") and addon.images
        assert addon.rule in {"retired", "match_minor", "skew", "minimum", "check"}
        assert (addon.rule == "minimum") == bool(addon.minimum)
    for provider in data.PROVIDERS:
        assert provider.extended_per_hour > provider.standard_per_hour
        for standard, extended in provider.calendar.values():
            assert date.fromisoformat(standard) < date.fromisoformat(extended)


def test_targets_are_the_next_three_minor_versions() -> None:
    assert scan.targets_from((1, 31)) == [(1, 32), (1, 33), (1, 34)]
    assert scan.minor_of("v1.31.4-eks-2d5f260") == (1, 31) and scan.minor_of("") is None


def report(**kw: Any) -> UpgradeReport:
    return UpgradeReport(
        cluster_id="c", current="1.31", current_full="v1.31.0", target=kw.get("target", "1.32"),
        targets=["1.32", "1.33", "1.34"], ready=True,
        support=scan.support_of(None, (1, 31), date(2026, 1, 1)),
        apis_cover="1.32", data_checked="2026-06",
    )  # fmt: skip


def test_the_report_needs_read_access_to_the_whole_cluster(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tests.test_metrics import CLUSTER, viewer_of_shop
    from tests.test_settings import KUBECONFIG

    client.post("/api/v1/settings/kubeconfigs", json={"name": "staging", "content": KUBECONFIG})
    asked: list[str | None] = []

    def fake(
        api: Any, cluster_id: str, target: str | None, today: date | None = None
    ) -> UpgradeReport:
        asked.append(target)
        return report(target=target or "1.32")

    monkeypatch.setattr(scan, "scan", fake)
    ok = client.get("/api/v1/upgrades", params={"cluster_id": CLUSTER, "target": "1.33"})
    assert ok.status_code == 200, ok.text
    assert ok.json()["target"] == "1.33" and asked == ["1.33"]
    assert (
        client.get(
            "/api/v1/upgrades", params={"cluster_id": CLUSTER, "target": "latest"}
        ).status_code
        == 422
    )
    assert client.get("/api/v1/upgrades", params={"cluster_id": "nope"}).status_code == 404

    viewer = viewer_of_shop(client)  # one namespace of the cluster
    assert viewer.get("/api/v1/upgrades", params={"cluster_id": CLUSTER}).status_code == 403
    assert asked == ["1.33"]
