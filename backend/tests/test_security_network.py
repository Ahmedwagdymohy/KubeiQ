"""Cluster Security's findings from network coverage and Gatekeeper, and who sees them."""

import asyncio
from typing import Any

import pytest
from fastapi.testclient import TestClient

from kubeiq.network import collect
from kubeiq.network.models import Direction, Mtls, NetworkCoverage, WorkloadCoverage
from kubeiq.products.security import gatekeeper, merge, network, service
from kubeiq.products.security.models import Check, Finding, ScanResult, Target
from tests.fake_api import FakeApi, deployment, meta, policy
from tests.test_security import CLUSTER, _kubescape, _viewer


def workload(
    name: str,
    ingress: str = "none",
    egress: str = "none",
    namespace: str = "shop",
    mtls: Mtls | None = None,
) -> WorkloadCoverage:
    return WorkloadCoverage(
        kind="Deployment",
        name=name,
        namespace=namespace,
        ingress=Direction(state=ingress),  # type: ignore[arg-type]
        egress=Direction(state=egress),  # type: ignore[arg-type]
        mtls=mtls,
    )


def found(*workloads: WorkloadCoverage, **more: Any) -> dict[str, Finding]:
    coverage = NetworkCoverage(workloads=list(workloads), **more)
    return {f"{f.checks[0].id} {f.target.name}": f for f in network.findings(coverage, "prod")}


def test_what_is_open_becomes_a_finding() -> None:
    result = found(workload("a"), workload("b", "limited"), workload("c", "denied", "denied"))
    assert set(result) == {"NET-INGRESS a", "NET-EGRESS b"}
    assert result["NET-INGRESS a"].severity == "medium"
    assert [c.id for c in result["NET-INGRESS a"].checks] == ["NET-INGRESS", "NET-EGRESS"]
    assert result["NET-EGRESS b"].severity == "low"


def test_what_is_not_known_never_does() -> None:
    unknown = Mtls(state="unknown")
    assert not found(
        workload("a", "unknown", "unknown", mtls=unknown), workload("b", "exempt", "exempt")
    )


def test_a_namespace_open_to_all() -> None:
    assert "NET-NAMESPACE shop" in found(workload("a"), workload("b", "open"))
    assert "NET-NAMESPACE shop" in found(workload("a"), workload("node", "exempt"))
    # One workload that is closed, or not known, and it is not all of them.
    assert "NET-NAMESPACE shop" not in found(workload("a"), workload("b", "denied"))
    assert "NET-NAMESPACE shop" not in found(workload("a"), workload("b", "unknown"))


def test_policies_nobody_applies() -> None:
    off = {"enforcement": "not_enforced", "plugin": "Flannel"}
    result = found(workload("a", "denied", "denied"), policies=3, **off)
    assert result["NET-ENFORCEMENT prod"].severity == "high"
    assert result["NET-ENFORCEMENT prod"].target.namespace is None
    assert not found(workload("a", "denied", "denied"), policies=0, **off)


@pytest.mark.parametrize(
    ("mtls", "severity"),
    [
        (Mtls(state="permissive", source="default"), "medium"),
        (Mtls(state="disabled", source="workload"), "high"),
        (Mtls(state="partial", source="workload", note="port 80 is disabled"), "medium"),
        (Mtls(state="partial", note="Only some of its pods are part of the mesh"), None),
        (Mtls(state="strict", source="mesh"), None),
        (Mtls(state="outside"), None),
    ],
)
def test_plain_text_in_the_mesh(mtls: Mtls, severity: str | None) -> None:
    result = found(workload("a", "limited", "limited", mtls=mtls)).get("NET-MTLS a")
    assert (result.severity if result else None) == severity


def test_kubescapes_check_and_ours_are_one_finding() -> None:
    target = Target(kind="Deployment", name="analytics", namespace="kubeiq-demo")
    ours = network.findings(
        NetworkCoverage(workloads=[workload("analytics", namespace="kubeiq-demo")]), "x"
    )
    result = merge.combine([_kubescape(), ScanResult(findings=ours)], set())
    mine = [
        f
        for f in result.findings
        if f.target == target and any(c.id in ("C-0030", "NET-INGRESS") for c in f.checks)
    ]
    assert len(mine) == 1 and mine[0].tools == ["kubeiq", "kubescape"]
    assert mine[0].title == "No network policy limits incoming and outgoing traffic"


def test_a_namespace_finding_belongs_to_its_namespace() -> None:
    theirs = Finding(
        key="k",
        title="Cluster internal networking",
        severity="medium",
        category="network",
        target=Target(kind="Namespace", name="shop"),
        checks=[Check(tool="kubescape", id="C-0054", name="Cluster internal networking")],
    )
    ours = network.findings(NetworkCoverage(workloads=[workload("a", "open")]), "x")
    result = merge.combine([ScanResult(findings=[theirs]), ScanResult(findings=ours)], set())
    joined = [f for f in result.findings if f.target.kind == "Namespace"]
    assert len(joined) == 1 and joined[0].target.namespace == "shop"


# --- Gatekeeper --------------------------------------------------------------------------------

CONSTRAINTS = "/apis/constraints.gatekeeper.sh/v1"


def constraint(name: str, action: str | None, total: int, *violations: dict[str, Any]) -> Any:
    return {
        "kind": "K8sRequiredLabels",
        "metadata": meta(name, None),
        "spec": {"enforcementAction": action} if action else {},
        "status": {
            "auditTimestamp": "2026-12-25T10:00:00Z",
            "totalViolations": total,
            "violations": list(violations),
        },
    }


def violation(name: str, message: str, namespace: str | None = "shop", **more: Any) -> Any:
    where = {"namespace": namespace} if namespace else {}
    return {"kind": "Pod", "name": name, "message": message, **where, **more}


@pytest.fixture
def cluster(monkeypatch: pytest.MonkeyPatch) -> FakeApi:
    api = FakeApi()
    api.groups()
    monkeypatch.setattr(gatekeeper, "get_json", api.get_json)
    monkeypatch.setattr(collect, "get_json", api.get_json)
    return api


def test_gatekeeper_violations(cluster: FakeApi) -> None:
    assert gatekeeper.collect(None) is None  # type: ignore[arg-type] # not installed
    cluster.groups(constraints_gatekeeper_sh=["k8srequiredlabels", "k8srequiredlabels/status"])
    cluster.serve(
        f"{CONSTRAINTS}/k8srequiredlabels",
        [
            constraint(
                "need-owner",
                None,
                57,
                violation("web", "missing label owner"),
                violation("web", "container a: password=hunter2secret"),
                violation("node-a", "x", None),
            ),
            constraint("try-out", "dryrun", 1, violation("web", "y")),
        ],
    )
    result, notes = gatekeeper.collect(None) or (None, None)  # type: ignore[arg-type]
    assert result and notes and "first violations" in notes[0]
    by_key = {f.key: f for f in result.findings}
    owner = by_key["gatekeeper:K8sRequiredLabels/need-owner:shop/Pod/web"]
    assert owner.severity == "high" and owner.category == "policy"  # deny is the default
    assert "missing label owner" in owner.description and "hunter2" not in owner.description
    assert by_key["gatekeeper:K8sRequiredLabels/try-out:shop/Pod/web"].severity == "low"
    assert by_key["gatekeeper:K8sRequiredLabels/need-owner:-/Pod/node-a"].target.namespace is None
    assert [(r.name, r.violations, r.listed) for r in result.rules] == [
        ("need-owner", 57, 3),
        ("try-out", 1, 1),
    ]
    # Two rules about one object stay two findings.
    assert len(merge.combine([result], set()).findings) == 3


def test_gatekeeper_with_the_old_role(cluster: FakeApi) -> None:
    cluster.groups(constraints_gatekeeper_sh=["k8srequiredlabels"])
    cluster.refuse(f"{CONSTRAINTS}/k8srequiredlabels")
    result, notes = gatekeeper.collect(None) or (None, None)  # type: ignore[arg-type]
    assert result is not None and not result.findings
    assert notes and "read-only role" in notes[0]


def test_a_scan_goes_on_without_what_it_may_not_read(cluster: FakeApi) -> None:
    cluster.refuse("/apis", *(f"/apis/apps/v1/{k}" for k in ("deployments", "daemonsets")))
    state, results, runs, checks = service.read_cluster(None, "x")  # type: ignore[arg-type]
    assert state is not None and [r.tool for r in runs] == ["kubeiq", "gatekeeper"]
    assert all(r.ok for r in runs) and runs[0].notes and runs[1].notes
    assert not [f for r in results for f in r.findings]
    assert checks.state == "not_installed" or checks.state == "unknown"


# --- The API -----------------------------------------------------------------------------------


def _store() -> None:
    async def run() -> None:
        from kubeiq.db.session import get_sessionmaker

        async with get_sessionmaker()() as session:
            scan = service.SecurityScan(cluster_id=CLUSTER, started_by="admin")
            session.add(scan)
            await session.commit()
            scan_id = scan.id
        state = NetworkCoverage(
            policies=4, workloads=[workload("a"), workload("b", namespace="billing")]
        )
        ours = ScanResult(findings=network.findings(state, "x"), coverage=state.workloads)
        gate = gatekeeper.parse([constraint("need-owner", "deny", 1, violation("web", "no owner"))])
        await service.save(scan_id, merge.combine([ours, gate], set()), [], {}, state)

    asyncio.run(run())


def test_the_network_view_follows_the_readers_namespaces(client: TestClient) -> None:
    viewer = _viewer(client, ["shop"])
    _store()
    params = {"cluster_id": CLUSTER}
    everything = client.get("/api/v1/security/network", params=params).json()
    assert {w["namespace"] for w in everything["workloads"]} == {"shop", "billing"}
    assert everything["summary"]["policies"] == 4
    assert "workloads" not in str(everything["summary"].get("missing"))
    mine = viewer.get("/api/v1/security/network", params=params).json()
    assert [w["name"] for w in mine["workloads"]] == ["a"] and mine["summary"]["policies"] == 0
    findings = viewer.get("/api/v1/security/findings", params=params).json()
    assert {f["target"]["namespace"] for f in findings} == {"shop"}
    assert any(f["category"] == "policy" for f in findings)
    # The rules and their counts span the cluster.
    assert client.get("/api/v1/security/policies", params=params).json()[0]["name"] == "need-owner"
    assert viewer.get("/api/v1/security/policies", params=params).status_code == 403
    other = {"cluster_id": "kubeconfig:other"}
    assert viewer.get("/api/v1/security/network", params=other).status_code == 403


def test_the_map_layer(client: TestClient, cluster: FakeApi) -> None:
    viewer = _viewer(client, ["shop"])
    base = "/namespaces/shop"
    cluster.serve(f"/apis/apps/v1{base}/deployments", [deployment("web")])
    cluster.serve(
        f"/apis/networking.k8s.io/v1{base}/networkpolicies", [policy("deny", podSelector={})]
    )
    path = "/api/v1/map/network"
    found = viewer.get(path, params={"cluster_id": CLUSTER, "namespace": "shop"})
    assert found.status_code == 200
    assert found.json()["workloads"][0]["ingress"] == {
        "state": "denied",
        "policies": ["deny"],
        "note": None,
    }
    for refused in ({"namespace": "billing"}, {}, {"namespace": "shop/../billing"}):
        params = {"cluster_id": CLUSTER, **refused}
        assert viewer.get(path, params=params).status_code == 403
    crooked = {"cluster_id": CLUSTER, "namespace": "shop/../billing"}
    assert client.get(path, params=crooked).status_code == 422
    assert client.get(path, params={"cluster_id": "kubeconfig:nope"}).status_code == 404


def test_scans_from_before_this_existed_still_open(client: TestClient) -> None:
    from tests.test_security import _store as old_scan

    old_scan(CLUSTER)
    found = client.get("/api/v1/security/network", params={"cluster_id": CLUSTER}).json()
    assert found == {"summary": None, "workloads": []}
    assert client.get("/api/v1/security/policies", params={"cluster_id": CLUSTER}).json() == []
