"""Runtime-aware ranking: what Kubescape's node agent says is loaded (ADR 0071)."""

import asyncio
from typing import Any

import pytest
from fastapi.testclient import TestClient

from kubeiq.products.security import inuse, merge, service
from kubeiq.products.security.models import (
    Scanner,
    ScanResult,
    Target,
    ToolRun,
    Vulnerability,
)
from tests.fake_api import FakeApi
from tests.test_security import CLUSTER, KUBECONFIG, _trivy, _viewer

API = f"/apis/{inuse.GROUP}/v1"
FRONTEND = {
    "kubescape.io/workload-kind": "Deployment",
    "kubescape.io/workload-name": "frontend",
    "kubescape.io/workload-namespace": "kubeiq-demo",
}


def manifest(
    name: str, context: str, *ids: str, image: str | None = "docker.io/library/nginx:1.25"
) -> dict[str, Any]:
    return {
        "metadata": {
            "name": name,
            "namespace": "kubescape",
            "labels": {**FRONTEND, "kubescape.io/context": context},
            "annotations": {"kubescape.io/image-tag": image} if image else {},
        },
        "spec": {"payload": {"matches": [{"vulnerability": {"id": i}} for i in ids]}},
    }


@pytest.fixture
def cluster(monkeypatch: pytest.MonkeyPatch) -> FakeApi:
    api = FakeApi()
    monkeypatch.setattr(inuse, "get_json", api.get_json)
    return api


def installed(cluster: FakeApi, *manifests: dict[str, Any]) -> None:
    cluster.groups(spdx_softwarecomposition_kubescape_io=["applicationprofiles"])
    profile = {
        "metadata": {
            "name": "replicaset-frontend-1",
            "namespace": "kubeiq-demo",
            "labels": FRONTEND,
            "annotations": {
                "kubescape.io/status": "completed",
                "kubescape.io/completion": "complete",
            },
        }
    }
    cluster.serve(f"{API}/applicationprofiles", [profile])
    # A list leaves the content out, like Kubescape's storage does.
    cluster.serve(f"{API}/vulnerabilitymanifests", [{"metadata": m["metadata"]} for m in manifests])
    for m in manifests:
        cluster.serve(
            f"{API}/namespaces/kubescape/vulnerabilitymanifests/{m['metadata']['name']}", m
        )


def test_without_kubescape_nothing_is_marked(cluster: FakeApi) -> None:
    cluster.groups(apps=["deployments"])
    found = inuse.collect(None)  # type: ignore[arg-type]
    assert found.state == "not_installed"
    vulns = _trivy().vulnerabilities
    usage = inuse.mark(vulns, found)
    assert (usage.loaded, usage.not_loaded, usage.unknown) == (0, 0, 3)
    assert all(v.loaded is None for v in vulns)


def test_the_node_agent_without_results_says_so(cluster: FakeApi) -> None:
    installed(cluster, manifest("all", "non-filtered", "CVE-2024-0001"))
    found = inuse.collect(None)  # type: ignore[arg-type]
    assert found.state == "recording" and "no list of loaded packages yet" in (found.note or "")
    assert found.profiled == {"kubeiq-demo/deployment/frontend"} and not found.loaded


def test_loaded_and_not_loaded(cluster: FakeApi) -> None:
    installed(cluster, manifest("frontend-nginx", "filtered", "CVE-2024-0003"))
    found = inuse.collect(None)  # type: ignore[arg-type]
    assert found.state == "ready"
    result = _trivy()
    usage = inuse.mark(result.vulnerabilities, found)
    assert (usage.loaded, usage.not_loaded, usage.unknown) == (1, 2, 0)
    assert usage.loaded_by_severity == {"critical": 0, "high": 1, "medium": 0, "low": 0}
    # The loaded high comes first; the critical that nothing loads goes below it.
    ranked = merge.combine([result], exposed=set()).vulnerabilities
    assert [(v.id, v.loaded) for v in ranked] == [
        ("CVE-2024-0003", True),
        ("CVE-2024-0001", False),
        ("CVE-2024-0002", False),
    ]


def test_a_vulnerability_two_scanners_report_is_marked_and_counted_once(cluster: FakeApi) -> None:
    """The cluster's own Trivy Operator reports what KubeiQ's Trivy found (ADR 0057): the rows
    become one before anything is marked, so the numbers count each vulnerability once."""
    installed(cluster, manifest("frontend-nginx", "filtered", "CVE-2024-0003"))
    found = inuse.collect(None)  # type: ignore[arg-type]
    ours = _trivy()
    theirs = ScanResult(
        vulnerabilities=[
            v.model_copy(
                update={
                    "image": f"docker.io/library/{v.image}",
                    "scanners": [Scanner(tool="trivy-operator")],
                },
                deep=True,
            )
            for v in ours.vulnerabilities
        ]
    )
    usage: list[inuse.RuntimeUse] = []
    combined = merge.combine(
        [ours, theirs], set(), lambda rows: usage.append(inuse.mark(rows, found))
    )
    assert (usage[0].loaded, usage[0].not_loaded, usage[0].unknown) == (1, 2, 0)
    assert [(v.id, v.loaded) for v in combined.vulnerabilities] == [
        ("CVE-2024-0003", True),
        ("CVE-2024-0001", False),
        ("CVE-2024-0002", False),
    ]
    assert all(
        len(v.workloads) == 1 and [s.tool for s in v.scanners] == ["trivy", "trivy-operator"]
        for v in combined.vulnerabilities
    )


def test_a_workload_without_results_stays_unknown(cluster: FakeApi) -> None:
    installed(cluster, manifest("frontend-nginx", "filtered", "CVE-2024-0003"))
    found = inuse.collect(None)  # type: ignore[arg-type]
    other = Target(kind="Deployment", name="api", namespace="shop")
    front = Target(kind="Deployment", name="frontend", namespace="kubeiq-demo")

    def vuln(cve: str, *workloads: Target) -> Vulnerability:
        return Vulnerability(
            image="nginx:1.25",
            id=cve,
            package="openssl",
            installed="3.0.0",
            severity="high",
            workloads=list(workloads),
        )

    vulns = [vuln("CVE-1", other), vuln("CVE-1", front, other), vuln("CVE-2024-0003", front, other)]
    inuse.mark(vulns, found)
    # Not loaded is only said when every workload that runs the image is known not to load it.
    assert [v.loaded for v in vulns] == [None, None, True]
    assert [w.loaded for w in vulns[1].workloads] == [False, None]


def test_an_old_role_is_explained(cluster: FakeApi) -> None:
    installed(cluster)
    cluster.refuse(f"{API}/applicationprofiles")
    found = inuse.collect(None)  # type: ignore[arg-type]
    assert found.state == "unreadable" and "read-only role" in (found.note or "")


def test_other_names_of_a_vulnerability_count() -> None:
    match = {
        "vulnerability": {"id": "GHSA-xxxx"},
        "relatedVulnerabilities": [{"id": "CVE-2024-0001"}],
    }
    assert inuse.cve_ids({"spec": {"payload": {"matches": [match]}}}) == {
        "GHSA-xxxx",
        "CVE-2024-0001",
    }


def test_the_install_command_is_complete() -> None:
    command = inuse.install_command("GKE Prod (eu)")
    assert "--set clusterName=gke-prod-eu " in command and "<" not in command
    assert "capabilities.relevancy=enable" in command


def _store(usage: inuse.RuntimeUse, result: ScanResult) -> None:
    async def run() -> None:
        from kubeiq.db.session import get_sessionmaker

        async with get_sessionmaker()() as session:
            scan = service.SecurityScan(cluster_id=CLUSTER, started_by="admin")
            session.add(scan)
            await session.commit()
        runs = [ToolRun(tool="trivy", version="0.75.0", ok=True)]
        combined = merge.combine([result], exposed=set())
        await service.save(scan.id, combined, runs, {}, usage=usage)

    asyncio.run(run())


def test_the_api_shows_the_marks_within_the_readers_namespaces(
    client: TestClient, cluster: FakeApi
) -> None:
    installed(cluster, manifest("frontend-nginx", "filtered", "CVE-2024-0003"))
    result = _trivy()
    extra = Vulnerability(
        image="redis:7",
        id="CVE-9",
        package="redis",
        installed="7.0",
        severity="critical",
        workloads=[Target(kind="Deployment", name="cache", namespace="other")],
    )
    result.vulnerabilities.append(extra)
    usage = inuse.mark(result.vulnerabilities, inuse.collect(None))  # type: ignore[arg-type]
    viewer = _viewer(client, ["kubeiq-demo"])
    assert KUBECONFIG
    _store(usage, result)
    params = {"cluster_id": CLUSTER}
    vulns = client.get("/api/v1/security/vulnerabilities", params=params).json()
    assert [(v["id"], v["loaded"]) for v in vulns] == [
        ("CVE-9", None),
        ("CVE-2024-0003", True),
        ("CVE-2024-0001", False),
        ("CVE-2024-0002", False),
    ]
    whole = client.get("/api/v1/security/in-use", params=params).json()
    assert whole["usage"]["state"] == "ready"
    assert (whole["usage"]["loaded"], whole["usage"]["unknown"]) == (1, 1)
    assert whole["command"].startswith("helm repo add kubescape")
    mine = viewer.get("/api/v1/security/in-use", params=params).json()["usage"]
    assert (mine["loaded"], mine["not_loaded"], mine["unknown"]) == (1, 2, 0)
    assert viewer.get("/api/v1/security/in-use", params={"cluster_id": "x"}).status_code == 403


# --- From the independent review of 2026-12-31 --------------------------------------------------


def _marks(cluster: FakeApi) -> tuple[inuse.InUse, list[bool | None]]:
    found = inuse.collect(None)  # type: ignore[arg-type]
    rows = [vulnerability("CVE-2024-0003"), vulnerability("CVE-2024-0002")]
    inuse.mark(rows, found)
    return found, [v.loaded for v in rows]


def vulnerability(cve: str, image: str = "nginx:1.25") -> Vulnerability:
    target = Target(kind="Deployment", namespace="kubeiq-demo", name="frontend")
    return Vulnerability(
        image=image,
        id=cve,
        package="p",
        installed="1",
        severity="critical",
        workloads=[target],
    )


def test_not_loaded_needs_a_finished_and_complete_list(
    cluster: FakeApi, monkeypatch: pytest.MonkeyPatch
) -> None:
    """M7: "not loaded" lowers a vulnerability, so it is said only from a list that is finished,
    whole, and about a workload the agent has finished watching."""
    installed(cluster, manifest("frontend-nginx", "filtered", "CVE-2024-0003"))
    assert _marks(cluster)[1] == [True, False]

    # The list says it is still being made.
    learning = manifest("frontend-nginx", "filtered", "CVE-2024-0003")
    learning["metadata"]["annotations"]["kubescape.io/status"] = "learning"
    installed(cluster, learning)
    found, marks = _marks(cluster)
    assert marks == [None, None] and found.partial == 1 and found.state == "recording"

    # One of the workload's two lists (one per container) is unfinished: the whole workload is.
    installed(
        cluster,
        manifest("frontend-nginx", "filtered", "CVE-2024-0003"),
        learning | {"metadata": {**learning["metadata"], "name": "frontend-sidecar"}},
    )
    assert _marks(cluster)[1] == [None, None]

    # Longer than KubeiQ reads: half a list cannot say what is not loaded.
    monkeypatch.setattr(inuse, "MAX_MATCHES", 1)
    installed(cluster, manifest("frontend-nginx", "filtered", "CVE-2024-0003", "CVE-2024-0009"))
    assert _marks(cluster)[1] == [None, None]
    monkeypatch.setattr(inuse, "MAX_MATCHES", 20000)

    # More lists than KubeiQ reads: the ones left out stay unknown, and the note says so.
    monkeypatch.setattr(inuse, "MAX_MANIFESTS", 0)
    installed(cluster, manifest("frontend-nginx", "filtered", "CVE-2024-0003"))
    assert _marks(cluster)[1] == [None, None]
    monkeypatch.setattr(inuse, "MAX_MANIFESTS", 400)

    # The agent has not finished watching the workload.
    installed(cluster, manifest("frontend-nginx", "filtered", "CVE-2024-0003"))
    profiles = cluster.answers[f"{API}/applicationprofiles"]
    profiles[0]["metadata"]["annotations"]["kubescape.io/status"] = "initializing"
    assert _marks(cluster)[1] == [None, None]


@pytest.mark.parametrize(
    "said",
    [
        {"kubescape.io/status": "ready"},  # still learning
        {"kubescape.io/completion": "partial"},  # the agent missed the start
        {"kubescape.io/completion": None},  # says nothing about it
    ],
)
def test_only_a_completed_and_complete_profile_counts(
    cluster: FakeApi, said: dict[str, str | None]
) -> None:
    """Second review: "ready" and "partial" profiles were taken as finished."""
    installed(cluster, manifest("frontend-nginx", "filtered", "CVE-2024-0003"))
    annotations = cluster.answers[f"{API}/applicationprofiles"][0]["metadata"]["annotations"]
    for name, value in said.items():
        annotations.pop(name)
        if value:
            annotations[name] = value
    found, marks = _marks(cluster)
    assert marks == [None, None] and not found.profiled and found.state == "recording"


def test_a_partial_list_is_not_used(cluster: FakeApi) -> None:
    partial = manifest("frontend-nginx", "filtered", "CVE-2024-0003")
    partial["metadata"]["annotations"]["kubescape.io/completion"] = "partial"
    installed(cluster, partial)
    assert _marks(cluster)[1] == [None, None]


def test_a_list_speaks_only_for_its_own_image(cluster: FakeApi) -> None:
    """Second review: the lists of a workload were merged, so a sidecar without a list of its
    own had every one of its vulnerabilities marked "not loaded"."""
    installed(cluster, manifest("frontend-nginx", "filtered", "CVE-2024-0003"))
    found = inuse.collect(None)  # type: ignore[arg-type]
    rows = [
        vulnerability("CVE-2024-0003"),
        vulnerability("CVE-2024-0002"),
        vulnerability("CVE-2024-0002", image="envoyproxy/envoy:v1.30"),  # the sidecar
        vulnerability("CVE-2024-0003", image="envoyproxy/envoy:v1.30"),  # loaded, but by nginx
    ]
    usage = inuse.mark(rows, found)
    assert [v.loaded for v in rows] == [True, False, None, None]
    assert (usage.loaded, usage.not_loaded, usage.unknown) == (1, 1, 2)

    # With a list of its own the sidecar is known too, and each image keeps its own answer.
    installed(
        cluster,
        manifest("frontend-nginx", "filtered", "CVE-2024-0003"),
        manifest("frontend-envoy", "filtered", "CVE-2024-0002", image="envoyproxy/envoy:v1.30"),
    )
    found = inuse.collect(None)  # type: ignore[arg-type]
    inuse.mark(rows, found)
    assert [v.loaded for v in rows] == [True, False, True, False]

    # A list that does not say which image it is about leaves the whole workload unknown.
    installed(
        cluster,
        manifest("frontend-nginx", "filtered", "CVE-2024-0003"),
        manifest("frontend-other", "filtered", "CVE-2024-0002", image=None),
    )
    found = inuse.collect(None)  # type: ignore[arg-type]
    inuse.mark(rows, found)
    assert [v.loaded for v in rows] == [None, None, None, None] and found.partial == 1


def test_an_image_has_one_name() -> None:
    assert inuse.image_keys("nginx") == inuse.image_keys("docker.io/library/nginx:latest")
    assert inuse.image_keys("ghcr.io/acme/api:1.2") == {"ghcr.io/acme/api:1.2"}
    assert inuse.image_keys("registry:5000/api") == {"registry:5000/api:latest"}
    digest = "sha256:" + "a" * 64
    assert inuse.image_keys(f"nginx:1.25@{digest}") == {"nginx:1.25", f"nginx@{digest}"}
    assert inuse.image_keys(f"docker-pullable://nginx@{digest}") == {f"nginx@{digest}"}
    assert inuse.image_keys(" ") == set()


def test_a_profile_cannot_speak_for_another_namespace(cluster: FakeApi) -> None:
    """A profile lives in its workload's namespace. One stored elsewhere that names this
    workload is someone else's word."""
    installed(cluster, manifest("frontend-nginx", "filtered", "CVE-2024-0003"))
    profiles = cluster.answers[f"{API}/applicationprofiles"]
    profiles[0]["metadata"]["namespace"] = "attacker"
    found, marks = _marks(cluster)
    assert found.profiled == set() and marks == [None, None]


def test_what_is_not_known_keeps_its_place_in_the_ranking() -> None:
    def row(cve: str, severity: str, loaded: bool | None) -> Vulnerability:
        made = vulnerability(cve).model_copy(update={"severity": severity, "loaded": loaded})
        return made

    rows = [
        row("low", "low", None),
        row("crit-unknown", "critical", None),
        row("crit-not", "critical", False),
        row("high-loaded", "high", True),
    ]
    result = merge.combine([ScanResult(vulnerabilities=rows)], set())
    ranked = [v.id for v in result.vulnerabilities]
    assert ranked == ["crit-unknown", "high-loaded", "low", "crit-not"]
