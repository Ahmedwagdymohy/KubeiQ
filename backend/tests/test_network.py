"""Network coverage: what policies and Istio mean for a workload, and saying "not known" instead of
guessing when something could not be read or judged."""

from typing import Any

import pytest

from kubeiq.network import calico, collect, istio, policies
from kubeiq.network.models import NetworkCoverage, WorkloadCoverage
from kubeiq.network.service import coverage
from tests.fake_api import FakeApi, deployment, meta, pod, policy

NETPOL = "/apis/networking.k8s.io/v1/networkpolicies"
DEPLOYMENTS = "/apis/apps/v1/deployments"
DAEMONSETS = "/apis/apps/v1/daemonsets"
CALICO = "/apis/crd.projectcalico.org/v1"
PEERS = "/apis/security.istio.io/v1/peerauthentications"


@pytest.fixture
def cluster(monkeypatch: pytest.MonkeyPatch) -> FakeApi:
    api = FakeApi()
    api.groups()
    for path in (
        NETPOL,
        DEPLOYMENTS,
        DAEMONSETS,
        "/apis/apps/v1/statefulsets",
        "/apis/batch/v1/jobs",
        "/apis/batch/v1/cronjobs",
        "/api/v1/pods",
    ):
        api.serve(path, [])
    api.serve("/api/v1/namespaces", [{"metadata": meta("shop", None, labels={"team": "web"})}])
    monkeypatch.setattr(collect, "get_json", api.get_json)
    return api


def read(namespace: str | None = None) -> NetworkCoverage:
    return coverage(None, namespace)  # type: ignore[arg-type]


def one(found: NetworkCoverage, name: str = "web") -> WorkloadCoverage:
    return next(w for w in found.workloads if w.name == name)


def states(cluster: FakeApi, *specs: dict[str, Any], **workload: Any) -> tuple[str, str]:
    cluster.serve(DEPLOYMENTS, [deployment("web", **workload)])
    cluster.serve(NETPOL, [policy(f"p{i}", **spec) for i, spec in enumerate(specs)])
    found = one(read())
    return found.ingress.state, found.egress.state


# --- Kubernetes network policies --------------------------------------------------------------

ANY = {"podSelector": {}}
PEER = {"podSelector": {"matchLabels": {"app": "api"}}}


@pytest.mark.parametrize(
    ("specs", "expected"),
    [
        ([], ("none", "none")),
        # An empty selector selects every pod of the namespace; no rules at all is a default deny.
        ([{**ANY, "policyTypes": ["Ingress"]}], ("denied", "none")),
        ([{**ANY, "policyTypes": ["Egress"]}], ("none", "denied")),
        ([{**ANY, "policyTypes": ["Ingress", "Egress"]}], ("denied", "denied")),
        # Without policyTypes: always ingress, egress only when it has egress rules.
        ([ANY], ("denied", "none")),
        ([{**ANY, "egress": [{"to": [PEER]}]}], ("denied", "limited")),
        ([{**ANY, "egress": []}], ("denied", "none")),
        # A rule without peers and ports allows everything; an empty list of them allows nothing.
        ([{**ANY, "ingress": [{}]}], ("open", "none")),
        ([{**ANY, "ingress": [{"from": []}]}], ("open", "none")),
        ([{**ANY, "ingress": []}], ("denied", "none")),
        ([{**ANY, "ingress": [{"ports": [{"port": 80}]}]}], ("limited", "none")),
        ([{**ANY, "ingress": [{"from": [{"ipBlock": {"cidr": "0.0.0.0/0"}}]}]}], ("open", "none")),
        (
            [
                {
                    **ANY,
                    "ingress": [
                        {"from": [{"ipBlock": {"cidr": "0.0.0.0/0", "except": ["10.0.0.0/8"]}}]}
                    ],
                }
            ],
            ("limited", "none"),
        ),
        # Policies add up: one that allows everything opens what another closes.
        ([ANY, {**ANY, "ingress": [{}]}], ("open", "none")),
        ([ANY, {**ANY, "ingress": [{"from": [PEER]}]}], ("limited", "none")),
        # A policy for other pods changes nothing.
        ([{"podSelector": {"matchLabels": {"app": "db"}}}], ("none", "none")),
        (
            [
                {
                    "podSelector": {
                        "matchExpressions": [
                            {"key": "app", "operator": "In", "values": ["web", "api"]}
                        ]
                    }
                }
            ],
            ("denied", "none"),
        ),
        # NotIn and DoesNotExist also select pods without the label.
        (
            [
                {
                    "podSelector": {
                        "matchExpressions": [{"key": "tier", "operator": "NotIn", "values": ["x"]}]
                    }
                }
            ],
            ("denied", "none"),
        ),
    ],
)
def test_policy_semantics(
    cluster: FakeApi, specs: list[dict[str, Any]], expected: tuple[str, str]
) -> None:
    assert states(cluster, *specs) == expected


def test_a_policy_of_another_namespace_does_not_count(cluster: FakeApi) -> None:
    cluster.serve(DEPLOYMENTS, [deployment("web")])
    cluster.serve(NETPOL, [policy("deny", "other", podSelector={})])
    assert one(read()).ingress.state == "none"


def test_host_network_pods_are_exempt(cluster: FakeApi) -> None:
    assert states(cluster, ANY, hostNetwork=True) == ("exempt", "exempt")


def test_a_policy_may_select_only_some_pods_of_a_workload(cluster: FakeApi) -> None:
    cluster.serve(DEPLOYMENTS, [deployment("web")])
    cluster.serve(
        "/api/v1/pods",
        [pod("web-1", labels={"app": "web", "canary": "yes"}), pod("web-2", labels={"app": "web"})],
    )
    cluster.serve(NETPOL, [policy("canary", podSelector={"matchLabels": {"canary": "yes"}})])
    found = one(read())
    assert found.ingress.state == "partial" and found.ingress.policies == ["canary"]


def test_bare_pods_and_jobs(cluster: FakeApi) -> None:
    job = deployment("import")
    done = {**deployment("old"), "status": {"conditions": [{"type": "Complete", "status": "True"}]}}
    cluster.serve("/apis/batch/v1/jobs", [job, done])
    cluster.serve("/api/v1/pods", [pod("debug", owned=False), pod("web-1", owned=True)])
    assert {w.ref for w in read().workloads} == {"Job/shop/import", "Pod/shop/debug"}


def test_every_page_is_read(cluster: FakeApi, monkeypatch: pytest.MonkeyPatch) -> None:
    cluster.page = 2
    cluster.serve(DEPLOYMENTS, [deployment(f"w{i}") for i in range(5)])
    assert len(read().workloads) == 5
    # Too many to read them all: the list is not complete, and that is said.
    monkeypatch.setattr(collect, "MAX_OBJECTS", 3)
    assert any("more than" in m for m in read().missing)


# --- Not known ---------------------------------------------------------------------------------


def test_unreadable_policies_are_not_absent_policies(cluster: FakeApi) -> None:
    cluster.serve(DEPLOYMENTS, [deployment("web")])
    cluster.refuse(NETPOL)
    found = read()
    assert one(found).ingress.state == "unknown"
    assert any("may not read network policies" in m for m in found.missing)


def test_discovery_that_fails_leaves_open_workloads_unknown(cluster: FakeApi) -> None:
    cluster.serve(DEPLOYMENTS, [deployment("web"), deployment("db")])
    cluster.serve(NETPOL, [policy("db", podSelector={"matchLabels": {"app": "db"}})])
    cluster.refuse("/apis")
    found = read()
    assert one(found).ingress.state == "unknown"
    assert one(found, "db").ingress.state == "denied"  # certain whatever else there is


def test_cilium_policies_make_open_workloads_unknown(cluster: FakeApi) -> None:
    cluster.groups(cilium_io=["ciliumnetworkpolicies", "ciliumclusterwidenetworkpolicies"])
    base = "/apis/cilium.io/v1"
    cluster.serve(f"{base}/ciliumnetworkpolicies", [policy("l7", "shop")])
    cluster.serve(f"{base}/ciliumclusterwidenetworkpolicies", [])
    cluster.serve(DEPLOYMENTS, [deployment("web"), deployment("job", "batch")])
    found = read()
    assert one(found).ingress.state == "unknown" and "Cilium" in (one(found).ingress.note or "")
    assert one(found, "job").ingress.state == "none"  # another namespace: nothing there
    # The role from before KubeiQ read them: not known anywhere, and it says what to do.
    cluster.refuse(f"{base}/ciliumclusterwidenetworkpolicies")
    found = read()
    assert one(found, "job").ingress.state == "unknown"
    assert any("read-only role" in m for m in found.missing)


@pytest.mark.parametrize(
    ("name", "arguments", "ready", "expected"),
    [
        ("calico-node", [], 3, "enforced"),
        ("calico-node", [], 0, "unknown"),  # there, but it does not run
        ("kube-flannel-ds", [], 1, "not_enforced"),
        ("aws-node", ["--enable-network-policy=false"], 1, "not_enforced"),
        ("aws-node", ["--enable-network-policy=true"], 1, "enforced"),
        ("aws-node", [], 1, "unknown"),
        ("kindnet", [], 1, "unknown"),
        ("fluentd", [], 1, "unknown"),
    ],
)
def test_whether_the_plugin_applies_policies(
    cluster: FakeApi, name: str, arguments: list[str], ready: int, expected: str
) -> None:
    obj = deployment(name, "kube-system", containers=[{"name": "c", "args": arguments}])
    cluster.serve(DAEMONSETS, [{**obj, "status": {"numberReady": ready}}])
    found = read()
    assert found.enforcement == expected
    assert (found.enforcement_note is None) == (expected == "enforced")


def test_flannel_beside_calico_is_canal(cluster: FakeApi) -> None:
    ready = {"status": {"numberReady": 1}}
    names = ("kube-flannel-ds", "calico-node")
    cluster.serve(DAEMONSETS, [{**deployment(n, "kube-system"), **ready} for n in names])
    assert read().enforcement == "enforced"


# --- Calico ------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("", True),
        ("all()", True),
        ("app == 'web'", True),
        ('app == "db"', False),
        ("app != 'db'", True),
        ("missing != 'x'", True),
        ("has(app) && !has(tier)", True),
        ("app in {'web', 'api'}", True),
        ("app not in {'web'}", False),
        ("tier not in {'x'}", True),
        ("app starts with 'we' && app ends with 'eb'", True),
        ("app contains 'e'", True),
        ("app == 'db' || (app == 'web' && has(app))", True),
        ("!(app == 'web')", False),
        ("app == 'db' && app == 'db' || app == 'web'", True),
        ("projectcalico.org/namespace == 'shop'", True),
        ("global()", False),
    ],
)
def test_calico_selectors(text: str, expected: bool) -> None:
    assert calico.selector(text)(calico.pod_labels("shop", {"app": "web"})) is expected


@pytest.mark.parametrize("text", ["app ==", "app == web", "has(", "a b c", "(" * 50, "app ~ 'x'"])
def test_calico_selectors_not_understood(text: str) -> None:
    with pytest.raises(calico.SelectorError):
        calico.selector(text)


def _calico(cluster: FakeApi, own: list[Any] = [], shared: list[Any] = []) -> WorkloadCoverage:  # noqa: B006
    cluster.groups(crd_projectcalico_org=["networkpolicies", "globalnetworkpolicies"])
    cluster.serve(f"{CALICO}/networkpolicies", own)
    cluster.serve(f"{CALICO}/globalnetworkpolicies", shared)
    cluster.serve(DEPLOYMENTS, [deployment("web")])
    return one(read())


def _global(name: str, **spec: Any) -> dict[str, Any]:
    return {"metadata": meta(name, None), "spec": spec}


@pytest.mark.parametrize(
    ("spec", "expected"),
    [
        ({"selector": "all()"}, ("denied", "none")),  # no types, no rules: ingress
        ({"egress": [{"action": "Allow"}]}, ("none", "open")),  # only egress rules: egress
        ({"types": ["Ingress", "Egress"]}, ("denied", "denied")),
        ({"ingress": [{"action": "Allow", "source": {"selector": "a == 'b'"}}]}, ("limited",) * 1),
        ({"ingress": [{"action": "Deny"}, {"action": "Allow"}]}, ("limited",)),
        ({"ingress": [{"action": "Pass"}]}, ("unknown",)),
        ({"namespaceSelector": "team == 'web'"}, ("denied",)),
        ({"namespaceSelector": "team == 'data'"}, ("none",)),
        ({"serviceAccountSelector": "a == 'b'"}, ("unknown",)),
        ({"selector": "app ~ 'x'"}, ("unknown",)),
        ({"preDNAT": True, "applyOnForward": True}, ("none",)),
    ],
)
def test_calico_policies(cluster: FakeApi, spec: dict[str, Any], expected: tuple[str, ...]) -> None:
    found = _calico(cluster, shared=[_global("base", **spec)])
    assert (found.ingress.state, found.egress.state)[: len(expected)] == expected
    # People who see one namespace are not told the name of something outside it.
    assert "base" not in found.ingress.policies


def test_calico_and_kubernetes_policies_together(cluster: FakeApi) -> None:
    cluster.serve(NETPOL, [policy("deny", podSelector={})])
    both = _calico(cluster, own=[policy("c", selector="all()")])
    assert both.ingress.state == "denied" and both.ingress.policies == ["deny", "c"]
    mixed = _calico(cluster, own=[policy("c", ingress=[{"action": "Allow"}])])
    assert mixed.ingress.state == "unknown"


def test_calico_without_permission(cluster: FakeApi) -> None:
    cluster.refuse(f"{CALICO}/globalnetworkpolicies")
    found = _calico(cluster)
    assert found.ingress.state == "unknown"
    assert any("Calico's cluster-wide policies" in m for m in read().missing)


# --- Istio -------------------------------------------------------------------------------------


def _peer(name: str, namespace: str, mode: str | None, **more: Any) -> dict[str, Any]:
    spec: dict[str, Any] = {"mtls": {"mode": mode}} if mode else {}
    created = more.pop("created", "2026-01-01T00:00:00Z")
    return {
        "metadata": meta(name, namespace, creationTimestamp=created),
        "spec": {**spec, **more},
    }


WEB = {"selector": {"matchLabels": {"app": "web"}}}


@pytest.mark.parametrize(
    ("found", "expected"),
    [
        ([], ("permissive", "default")),
        ([_peer("m", "istio-system", "STRICT")], ("strict", "mesh")),
        (
            [_peer("m", "istio-system", "STRICT"), _peer("n", "shop", "PERMISSIVE")],
            ("permissive", "namespace"),
        ),
        (
            [_peer("n", "shop", "STRICT"), _peer("w", "shop", "DISABLE", **WEB)],
            ("disabled", "workload"),
        ),
        # UNSET, or no mode, asks the next one up.
        ([_peer("m", "istio-system", "STRICT"), _peer("n", "shop", "UNSET")], ("strict", "mesh")),
        ([_peer("n", "shop", "STRICT"), _peer("w", "shop", None, **WEB)], ("strict", "namespace")),
        # Another namespace's, and one for other pods.
        ([_peer("n", "other", "STRICT")], ("permissive", "default")),
        (
            [_peer("w", "shop", "STRICT", selector={"matchLabels": {"app": "db"}})],
            ("permissive", "default"),
        ),
        # Two at one level: the oldest.
        (
            [
                _peer("new", "shop", "PERMISSIVE", created="2026-02-01T00:00:00Z"),
                _peer("old", "shop", "STRICT", created="2026-01-01T00:00:00Z"),
            ],
            ("strict", "namespace"),
        ),
        # One port differs.
        (
            [_peer("w", "shop", "STRICT", **WEB, portLevelMtls={"8080": {"mode": "DISABLE"}})],
            ("partial", "workload"),
        ),
        (
            [_peer("w", "shop", "STRICT", **WEB, portLevelMtls={"8080": {"mode": "UNSET"}})],
            ("strict", "workload"),
        ),
        # A selector in the root namespace does not reach other namespaces.
        ([_peer("w", "istio-system", "STRICT", **WEB)], ("permissive", "default")),
    ],
)
def test_peer_authentication_precedence(
    found: list[dict[str, Any]], expected: tuple[str, str]
) -> None:
    peers = [istio.PeerAuthentication.parse(p) for p in found]
    result = istio.effective(peers, "istio-system", "shop", {"app": "web"})
    assert (result.state, result.source) == expected


def _istio(cluster: FakeApi, pods: list[dict[str, Any]]) -> None:
    cluster.groups(security_istio_io=["peerauthentications"])
    cluster.serve(PEERS, [])
    cluster.serve(DEPLOYMENTS, [deployment("web")])
    cluster.serve("/api/v1/pods", pods)
    cluster.serve("/api/v1/namespaces/istio-system/configmaps/istio", {"data": {"mesh": "a: b\n"}})


def test_istio_from_the_cluster(cluster: FakeApi) -> None:
    labels = {"app": "web"}
    inside = pod("web-1", labels=labels, containers=("app", "istio-proxy"))
    _istio(cluster, [inside])
    found = one(read()).mtls
    assert found and (found.state, found.source) == ("permissive", "default")

    _istio(cluster, [pod("web-1", labels=labels)])
    assert (m := one(read()).mtls) and m.state == "outside"
    _istio(cluster, [inside, pod("web-2", labels=labels)])
    assert (m := one(read()).mtls) and m.state == "partial"
    _istio(cluster, [])
    assert (m := one(read()).mtls) and m.state == "unknown"

    # The mesh's own root namespace, from its settings.
    _istio(cluster, [inside])
    cluster.serve(
        "/api/v1/namespaces/istio-system/configmaps/istio",
        {"data": {"mesh": "x: y\nrootNamespace: mesh-config\n"}},
    )
    cluster.serve(PEERS, [_peer("default", "mesh-config", "STRICT")])
    assert (m := one(read()).mtls) and (m.state, m.source) == ("strict", "mesh")
    # Settings that cannot be read: without a policy closer by, the mode is not known.
    del cluster.answers["/api/v1/namespaces/istio-system/configmaps/istio"]
    assert (m := one(read()).mtls) and m.state == "unknown"
    cluster.refuse(PEERS)
    assert (m := one(read()).mtls) and m.state == "unknown"


def test_no_istio_no_mtls(cluster: FakeApi) -> None:
    cluster.serve(DEPLOYMENTS, [deployment("web")])
    found = read()
    assert not found.istio and one(found).mtls is None


def test_one_namespace_reads_that_namespace(cluster: FakeApi) -> None:
    ns = "/namespaces/shop"
    cluster.groups(security_istio_io=["peerauthentications"])
    cluster.serve(f"/apis/apps/v1{ns}/deployments", [deployment("web")])
    cluster.serve(f"/apis/networking.k8s.io/v1{ns}/networkpolicies", [policy("deny", **ANY)])
    cluster.serve(
        f"/api/v1{ns}/pods", [pod("w", labels={"app": "web"}, containers=("istio-proxy",))]
    )
    cluster.serve(f"/api/v1{ns}", {"metadata": meta("shop", None)})
    cluster.serve("/api/v1/namespaces/istio-system/configmaps/istio", {"data": {}})
    cluster.serve(f"/apis/security.istio.io/v1{ns}/peerauthentications", [])
    # The mesh-wide default lies outside the namespace and still decides.
    root = "/apis/security.istio.io/v1/namespaces/istio-system/peerauthentications"
    cluster.serve(root, [_peer("default", "istio-system", "STRICT")])
    found = one(read("shop"))
    assert found.ingress.state == "denied" and found.mtls and found.mtls.state == "strict"
    listed = {c for c in cluster.calls if c.startswith("/api") and "namespaces/" not in c}
    # Only discovery and the network plugin are read outside of it, never other people's objects.
    assert not {c for c in listed if c.endswith(("pods", "deployments", "policies"))}


def test_the_policy_parser_takes_null_fields() -> None:
    found = policies.Policy.parse(
        policy("p", podSelector=None, ingress=None, egress=None, policyTypes=None)
    )
    assert found.selector.everything and found.types == {"Ingress"}
