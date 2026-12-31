"""Upgrade Advisor (ADR 0044): removed APIs, add-ons, node skew, support windows."""

from datetime import date
from typing import Any

import pytest
from fastapi.testclient import TestClient
from kubernetes.client.exceptions import ApiException

from kubeiq.clusters import kube
from kubeiq.core import config
from kubeiq.products.upgrades import api as upgrades_api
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


class Page:
    """A streaming response: the API server's metrics page, in pieces."""

    def __init__(self, text: str) -> None:
        self.text, self.released, self.sent = text.encode(), False, 0

    def stream(self, size: int, decode_content: bool = True) -> Any:
        for at in range(0, len(self.text), size):
            self.sent += 1
            yield self.text[at : at + size]

    def close(self) -> None:
        self.closed = True

    closed = False

    def release_conn(self) -> None:
        self.released = self.closed  # handed back only once it is closed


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

    def open_stream(self, api: Any, path: str, **kw: Any) -> Page:
        assert path == "/metrics"
        if "metrics" in self.refuse:
            raise ApiException(status=self.refuse["metrics"])
        self.page = Page(self.objects.get("metrics", ""))
        return self.page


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

    # Only the note of a past ``kubectl apply`` says so, and today's writer uses batch/v1: a
    # warning. It would otherwise block for ever, since nothing rewrites that note.
    cron = found[("CronJob", "report")]
    assert cron.writers[0].manager == "kubectl apply (last applied)" and cron.level == "warning"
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

    monkeypatch.setattr(kube, "open_stream", refuse)
    calls, unknown = scan.api_calls(object(), (1, 32))
    assert calls == [] and unknown is not None and "/metrics" in unknown.why


def test_the_metrics_page_is_read_as_it_arrives_and_not_for_ever(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Found on a real cluster behind a slow link: the page is megabytes, and reading all of it
    took minutes, so the whole check timed out."""
    noise = "\n".join(
        f'apiserver_request_duration_seconds_bucket{{le="{i}"}} 1' for i in range(9000)
    )
    fake = Cluster({"metrics": f"{noise}\n{METRICS}\n{noise}"})
    monkeypatch.setattr(kube, "open_stream", fake.open_stream)
    calls, unknown = scan.api_calls(object(), (1, 32))
    assert unknown is None and [c.resource for c in calls] == [
        "poddisruptionbudgets", "widgets", "endpoints",
    ]  # fmt: skip
    assert fake.page.released

    # Too slow: it stops, lets the connection go, and says so. Nothing is guessed from a part.
    ticks = iter(range(0, 10_000, 7))
    monkeypatch.setattr(scan.time, "monotonic", lambda: float(next(ticks)))
    calls, unknown = scan.api_calls(object(), (1, 32))
    assert calls == [] and unknown is not None
    assert f"did not arrive within {scan.METRICS_SECONDS} seconds" in unknown.why
    assert fake.page.released and fake.page.sent < 10

    # Too large: the same.
    monkeypatch.undo()
    monkeypatch.setattr(kube, "open_stream", fake.open_stream)
    monkeypatch.setattr(scan, "MAX_METRICS_BYTES", 20_000)
    calls, unknown = scan.api_calls(object(), (1, 32))
    assert calls == [] and unknown is not None and fake.page.released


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
    # Worth knowing, with the project's own announcement; it blocks and warns about nothing.
    nginx = found["ingress-nginx"]
    assert nginx.level == "info" and "stopped maintaining ingress-nginx" in nginx.summary
    assert nginx.link == "https://kubernetes.io/blog/2025/11/11/ingress-nginx-retirement/"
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
    # No rule, so no verdict, and no link to a page nobody read.
    assert found["cert-manager"].level == "info" and "no rule" in found["cert-manager"].summary
    assert found["cert-manager"].link is None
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
    assert "too far behind Kubernetes 1.32" in found[0].summary
    fine = scan.node_findings({"a": "v1.31.2", "b": "v1.30.1"}, (1, 31), (1, 32))
    assert [f.level for f in fine] == ["ok"] and "1 on 1.30, 1 on 1.31" in fine[0].summary
    # A kubelet older than 1.25 may be two behind, a newer one three: the rule goes by the
    # kubelet's own version, as the version skew policy words it.
    assert scan.node_findings({"a": "v1.24.0"}, (1, 26), (1, 27))[0].level == "blocker"
    assert scan.node_findings({"a": "v1.24.0"}, (1, 25), (1, 26))[0].level == "ok"
    assert scan.node_findings({"a": "v1.25.0"}, (1, 27), (1, 28))[0].level == "ok"
    assert scan.node_findings({"a": "v1.25.0"}, (1, 28), (1, 29))[0].level == "blocker"


def test_the_provider_is_read_from_the_cluster_itself() -> None:
    assert scan.provider_of("v1.31.4-eks-2d5f260", []).id == "eks"  # type: ignore[union-attr]
    assert scan.provider_of("v1.31.4-gke.1183000", []).id == "gke"  # type: ignore[union-attr]
    aks = "azure:///subscriptions/x/resourceGroups/mc_rg_c_westeurope/providers/Microsoft.Compute/virtualMachineScaleSets/aks-nodepool1-123-vmss/virtualMachines/0"
    assert scan.provider_of("v1.31.4", [aks]).id == "aks"  # type: ignore[union-attr]
    assert scan.provider_of("v1.31.4", ["kind://docker/kq/kq-control-plane"]) is None


def test_a_provider_s_dates_and_prices_are_not_shown_until_someone_turns_them_on() -> None:
    eks = next(p for p in data.PROVIDERS if p.id == "eks")
    for version in ((1, 24), (1, 29), (1, 31), (1, 32), (1, 37)):
        quiet = scan.support_of(eks, version, date(2026, 12, 31))
        assert (quiet.level, quiet.provider) == ("info", "Amazon EKS")
        assert quiet.standard_until is None and quiet.extended_until is None
        assert quiet.extra_per_month is None and quiet.as_of is None
        assert not any(sign in quiet.summary for sign in ("$", "month", "202"))
        assert quiet.link == eks.link and "on the provider's page" in quiet.summary
    assert config.Settings().upgrade_provider_dates is False


def test_with_them_on_support_says_what_staying_behind_costs_and_never_guesses() -> None:
    eks = next(p for p in data.PROVIDERS if p.id == "eks")

    def support(version: tuple[int, int], day: date) -> Any:
        found = scan.support_of(eks, version, day, dates_on=True)
        assert found.as_of == data.SUPPORT_AS_OF  # shown as "as of", with the provider's page
        return found

    standard = support((1, 32), date(2026, 1, 10))
    assert standard.level == "ok" and standard.standard_until == "2026-03-23"
    soon = support((1, 32), date(2026, 3, 1))
    assert soon.level == "warning" and "in 22 days" in soon.summary
    extended = support((1, 31), date(2026, 3, 1))
    assert extended.level == "warning" and extended.extra_per_month == 365
    assert "about $365 more per month" in extended.summary
    over = support((1, 29), date(2026, 6, 1))
    assert over.level == "blocker" and "ended on 2026-03-23" in over.summary
    old = support((1, 24), date(2026, 6, 1))
    assert old.level == "blocker" and "past standard support" in old.summary
    # A version after the calendar: no date, no cost, a link.
    new = support((1, 37), date(2026, 12, 31))
    assert new.level == "info" and new.standard_until is None and new.extra_per_month is None
    assert "not in KubeiQ's calendar" in new.summary and new.link
    assert scan.support_of(None, (1, 31), date(2026, 1, 1), dates_on=True).provider is None


def test_the_tables_are_consistent() -> None:
    for removed in data.REMOVED_APIS:
        assert removed.removed_in <= data.APIS_COVER
        assert removed.replacement or removed.note
        assert removed.replacement != removed.api_version
    ids = [a.id for a in data.ADDONS]
    assert len(ids) == len(set(ids))
    for addon in data.ADDONS:
        assert addon.images
        assert addon.rule in {"retired", "match_minor", "skew", "minimum", "check"}
        assert (addon.rule == "minimum") == bool(addon.minimum)
        # A link stands for a rule somebody read on that page, and for nothing else.
        assert (addon.link is None) == (addon.rule == "check"), addon.id
        assert addon.link is None or addon.link.startswith("https://")
    # Every kind of every removal is looked at one way or another: none is passed over.
    for removed in data.REMOVED_APIS:
        for kind in removed.kinds:
            homes = [kind in data.KIND_HOME, kind in data.GONE, kind in data.COUNTED_ONLY]
            assert sum(homes) == 1, kind
    assert set(data.COUNTED_RESOURCES) == set(data.COUNTED_ONLY)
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
        apis_cover="1.32", data_checked="2026-12-31",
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
    upgrades_api.forget()
    ok = client.get("/api/v1/upgrades", params={"cluster_id": CLUSTER, "target": "1.33"})
    assert ok.status_code == 200, ok.text
    assert ok.json()["target"] == "1.33" and asked == ["1.33"]
    # Asked again within the minute, the cluster is not read again.
    again = client.get("/api/v1/upgrades", params={"cluster_id": CLUSTER, "target": "1.33"})
    assert again.json() == ok.json() and asked == ["1.33"]
    assert client.get("/api/v1/upgrades", params={"cluster_id": CLUSTER}).status_code == 200
    assert asked == ["1.33", None]
    assert (
        client.get(
            "/api/v1/upgrades", params={"cluster_id": CLUSTER, "target": "latest"}
        ).status_code
        == 422
    )
    assert client.get("/api/v1/upgrades", params={"cluster_id": "nope"}).status_code == 404

    viewer = viewer_of_shop(client)  # one namespace of the cluster
    assert viewer.get("/api/v1/upgrades", params={"cluster_id": CLUSTER}).status_code == 403
    assert asked == ["1.33", None]  # the refused request read nothing


# --- Never green on what was not read (review M11, M12) ---------------------------------------


class Paged(Cluster):
    """A cluster that always has another page of the kinds in ``endless``."""

    def __init__(self, objects: dict[str, list[dict[str, Any]]], endless: set[str]) -> None:
        super().__init__(objects)
        self.endless = endless

    def request(self, api: Any, method: str, path: str, **kw: Any) -> Any:
        answer = super().request(api, method, path, **kw)
        resource = path.rsplit("/", 1)[-1]
        if resource in self.endless:
            fill = [obj(f"p{len(self.asked)}-{i}", "shop") for i in range(scan.PAGE)]
            return {"items": fill, "metadata": {"continue": "more"}}
        return answer


def test_objects_past_the_cut_are_named_as_not_checked(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = Paged({}, endless={"replicasets"})
    monkeypatch.setattr(kube, "request", fake.request)
    findings, unknown, scanned, _ = scan.api_findings(object(), (1, 31), (1, 32))
    assert findings == [] and scanned == scan.MAX_OBJECTS_PER_KIND
    (cut,) = unknown
    assert cut.what == f"ReplicaSet objects after the first {scan.MAX_OBJECTS_PER_KIND}"
    assert "were not looked at" in cut.why
    pages = [path for path, _ in fake.asked if path.endswith("/replicasets")]
    assert len(pages) == scan.MAX_OBJECTS_PER_KIND // scan.PAGE  # it stops asking


def test_a_kind_that_is_gone_is_looked_for_where_it_last_lived(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = Cluster(
        {"podsecuritypolicies": [obj("restricted", None, managed("helm", "policy/v1beta1"))]}
    )
    monkeypatch.setattr(kube, "request", fake.request)
    findings, unknown, _, _ = scan.api_findings(object(), (1, 24), (1, 25))
    (psp,) = findings
    assert (psp.kind, psp.name, psp.level, psp.removed_in) == (
        "PodSecurityPolicy", "restricted", "blocker", "1.25",
    )  # fmt: skip
    assert psp.replacement is None and "Pod Security Admission" in psp.advice
    assert psp.command == "kubectl get podsecuritypolicies.policy restricted -o yaml"
    assert ("/apis/policy/v1beta1/podsecuritypolicies", kube.METADATA_LIST) in fake.asked
    assert unknown == []
    # Two versions before it goes, it is a warning; where the kind is not served, nothing.
    early, *_ = scan.api_findings(object(), (1, 22), (1, 23))
    assert [f.level for f in early] == ["warning"]
    gone = Cluster({}, refuse={"podsecuritypolicies": 404})
    monkeypatch.setattr(kube, "request", gone.request)
    assert scan.api_findings(object(), (1, 31), (1, 32))[:2] == ([], [])
    # Not allowed to look is said, never passed over.
    closed = Cluster({}, refuse={"podsecuritypolicies": 403})
    monkeypatch.setattr(kube, "request", closed.request)
    _, unknown, _, _ = scan.api_findings(object(), (1, 24), (1, 25))
    assert [u.what for u in unknown] == ["PodSecurityPolicy objects"]


def test_the_kinds_the_review_found_skipped_are_listed_now(cluster: Cluster) -> None:
    scan.api_findings(object(), (1, 31), (1, 32))
    listed = {path.rsplit("/", 1)[-1] for path, _ in cluster.asked}
    assert {
        "endpointslices", "csinodes", "csistoragecapacities", "volumeattachments", "leases",
        "certificatesigningrequests", "podsecuritypolicies",
    } <= listed  # fmt: skip


class Workloads:
    """The apps API of a cluster with ``count`` Deployments and one DaemonSet."""

    def __init__(self, count: int, proxies: list[tuple[str, str]]) -> None:
        self.count, self.proxies, self.asked = count, proxies, 0

    def _item(self, namespace: str, name: str, image: str) -> Any:
        from types import SimpleNamespace as N

        pod = N(containers=[N(image=image)])
        return N(metadata=N(namespace=namespace, name=name), spec=N(template=N(spec=pod)))

    def list_deployment_for_all_namespaces(self, **kw: Any) -> Any:
        from types import SimpleNamespace as N

        assert kw["limit"] == scan.PAGE
        start = int(kw.get("_continue") or 0)
        self.asked += 1
        end = min(start + scan.PAGE, self.count)
        items = [self._item("shop", f"web-{i}", "nginx:1.27") for i in range(start, end)]
        return N(items=items, metadata=N(_continue=str(end) if end < self.count else None))

    def list_daemon_set_for_all_namespaces(self, **kw: Any) -> Any:
        from types import SimpleNamespace as N

        items = [self._item(ns, "kube-proxy", image) for ns, image in self.proxies]
        return N(items=items, metadata=N(_continue=None))


def test_workloads_are_read_page_by_page_and_a_cut_is_said(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    some = Workloads(scan.PAGE * 2 + 3, [("kube-system", "registry.k8s.io/kube-proxy:v1.31.0")])
    monkeypatch.setattr(scan, "AppsV1Api", lambda api: some)
    images, cut = scan._workload_images(object())
    assert len(images) == scan.PAGE * 2 + 4 and cut == [] and some.asked == 3

    many = Workloads(scan.MAX_WORKLOADS + scan.PAGE, [])
    monkeypatch.setattr(scan, "AppsV1Api", lambda api: many)
    images, cut = scan._workload_images(object())
    assert len(images) == scan.MAX_WORKLOADS and cut == ["Deployment"]


def test_an_image_that_only_looks_like_an_addon_does_not_hide_the_real_one() -> None:
    images = [
        ("Deployment/aaa/decoy", "docker.io/someone/kube-proxy:v1.31.0"),  # fine, and listed first
        ("DaemonSet/kube-system/kube-proxy", "registry.k8s.io/kube-proxy:v1.27.9"),
    ]
    (found,) = scan.addon_findings(images, (1, 31), (1, 32))
    assert (found.level, found.where) == ("blocker", "DaemonSet/kube-system/kube-proxy")
    # Among equals, the one in kube-system is the one shown.
    images[1] = ("DaemonSet/kube-system/kube-proxy", "registry.k8s.io/kube-proxy:v1.31.2")
    (found,) = scan.addon_findings(images, (1, 31), (1, 32))
    assert (found.level, found.where) == ("ok", "DaemonSet/kube-system/kube-proxy")
    # A kube-proxy older than 1.25 may be two behind, not three.
    old = [("DaemonSet/kube-system/kube-proxy", "registry.k8s.io/kube-proxy:v1.24.3")]
    assert scan.addon_findings(old, (1, 26), (1, 27))[0].level == "blocker"
    assert scan.addon_findings(old, (1, 25), (1, 26))[0].level == "ok"


class Whole:
    """Everything ``scan.scan`` reads, with switches for what goes missing."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, version: str = "v1.31.4") -> None:
        from types import SimpleNamespace as N

        self.kube = Paged({"metrics": METRICS.replace("1.25", "1.40")}, endless=set())
        self.apps = Workloads(3, [("kube-system", "registry.k8s.io/kube-proxy:v1.31.0")])
        node = N(
            metadata=N(name="n1"),
            status=N(node_info=N(kubelet_version="v1.31.2")),
            spec=N(provider_id="kind://docker/x/n1"),
        )
        monkeypatch.setattr(kube, "request", self.kube.request)
        monkeypatch.setattr(kube, "open_stream", self.kube.open_stream)
        monkeypatch.setattr(scan, "AppsV1Api", lambda api: self.apps)
        monkeypatch.setattr(
            scan, "VersionApi", lambda api: N(get_code=lambda **kw: N(git_version=version))
        )
        self.nodes = [node]
        monkeypatch.setattr(
            scan, "CoreV1Api", lambda api: N(list_node=lambda **kw: N(items=self.nodes))
        )


def test_ready_only_when_everything_was_read(monkeypatch: pytest.MonkeyPatch) -> None:
    whole = Whole(monkeypatch)
    clean = scan.scan(object(), "c", None)
    assert clean.ready and clean.unknown == [] and not clean.truncated
    assert (clean.data_checked, clean.apis_source) == (data.APIS_CHECKED, data.APIS_SOURCE)
    assert clean.support.provider is None

    whole.kube.endless = {"leases"}
    cut = scan.scan(object(), "c", None)
    assert not cut.ready and [u.what for u in cut.unknown] == [
        f"Lease objects after the first {scan.MAX_OBJECTS_PER_KIND}"
    ]

    whole.kube.endless = set()
    whole.apps.count = scan.MAX_WORKLOADS + 1
    many = scan.scan(object(), "c", None)
    assert not many.ready and "Deployments not read" in many.unknown[0].what

    whole.apps.count = 3
    whole.kube.refuse = {"metrics": 403}
    blind = scan.scan(object(), "c", None)
    assert not blind.ready and [u.what for u in blind.unknown] == ["Calls to deprecated APIs"]


def test_nodes_whose_version_was_not_read_are_not_called_fine(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from types import SimpleNamespace as N

    whole = Whole(monkeypatch)
    whole.nodes = [N(metadata=N(name="n1"), status=None, spec=None)]
    unread = scan.scan(object(), "c", None)
    assert not unread.ready and [(u.what, u.why) for u in unread.unknown] == [
        ("Node versions", "KubeiQ could not read the kubelet version of 1 of 1 nodes")
    ]
    whole.nodes = []
    none = scan.scan(object(), "c", None)
    assert not none.ready and "listed no nodes" in none.unknown[0].why
    assert none.nodes == []


def test_a_cluster_that_says_not_found_to_everything_is_not_ready(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A proxy in front of the cluster that answers 404 for every path."""
    whole = Whole(monkeypatch)

    def nothing(api: Any, method: str, path: str, **kw: Any) -> Any:
        raise ApiException(status=404)

    monkeypatch.setattr(kube, "request", nothing)
    report = scan.scan(object(), "c", None)
    assert not report.ready
    assert "Objects written with APIs that are going away" in [u.what for u in report.unknown]
    assert whole.kube.asked == []


@pytest.mark.parametrize(
    "page",
    ["\n" * 50_000, "x" * 50_000, " \n\t\n" * 20_000],
    ids=["blank lines", "one endless line", "white space"],
)
def test_the_metrics_page_is_bounded_by_its_bytes_whatever_is_in_them(
    monkeypatch: pytest.MonkeyPatch, page: str
) -> None:
    fake = Cluster({"metrics": page + "\n" + METRICS})
    monkeypatch.setattr(kube, "open_stream", fake.open_stream)
    monkeypatch.setattr(scan, "MAX_METRICS_BYTES", 20_000)
    monkeypatch.setattr(kube, "MAX_LINE_BYTES", 30_000)
    calls, unknown = scan.api_calls(object(), (1, 32))
    assert calls == [] and unknown is not None and fake.page.released
    assert fake.page.sent <= 20_000 // 4096 + 2  # it stopped there: the rest was never read

    # The same for time, with nothing but blank lines arriving.
    monkeypatch.setattr(scan, "MAX_METRICS_BYTES", 10**9)
    ticks = iter(range(0, 10_000, 7))
    monkeypatch.setattr(scan.time, "monotonic", lambda: float(next(ticks)))
    calls, unknown = scan.api_calls(object(), (1, 32))
    assert calls == [] and unknown is not None and fake.page.sent < 10


def test_one_endless_line_is_not_kept_in_memory(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = Cluster({"metrics": "x" * 200_000})
    monkeypatch.setattr(kube, "open_stream", fake.open_stream)
    monkeypatch.setattr(kube, "MAX_LINE_BYTES", 30_000)
    calls, unknown = scan.api_calls(object(), (1, 32))
    assert calls == [] and unknown is not None and fake.page.sent <= 30_000 // 4096 + 2


def test_reviews_and_events_are_said_when_their_only_check_cannot_run(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    whole = Whole(monkeypatch, version="v1.24.17")
    whole.apps.proxies = [("kube-system", "registry.k8s.io/kube-proxy:v1.24.17")]
    whole.kube.refuse = {"metrics": 403}
    report = scan.scan(object(), "c", "1.25")
    assert [u.what for u in report.unknown] == [
        "Calls to deprecated APIs",
        "Clients of Event in a version that 1.25 removes",
    ]
    # With the counter readable, an old client of events is a finding like any other.
    whole.kube.refuse = {}
    whole.kube.objects["metrics"] = counted("events.k8s.io", "v1beta1", "events", "1.25")
    (call,) = scan.scan(object(), "c", "1.25").api_calls
    assert (call.level, call.replacement) == ("blocker", "events.k8s.io/v1")
