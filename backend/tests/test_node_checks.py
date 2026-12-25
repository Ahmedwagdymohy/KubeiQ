"""Node checks (ADR 0035): kube-bench's reports are read from pod logs, which anyone who may create
pods in that namespace can write. The fixture is a report in kube-bench's format, made for this."""

import asyncio
import json
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
import yaml
from fastapi.testclient import TestClient
from kubernetes.client.exceptions import ApiException

from kubeiq.clusters.registry import ClusterRegistry
from kubeiq.core.config import get_settings
from kubeiq.products.security import ai, nodes, service
from kubeiq.products.security.models import Finding, Target
from tests.fake_api import FakeApi
from tests.test_security import CLUSTER, FIXTURES, KUBECONFIG, _viewer

ROOT = Path(__file__).parents[2]
NOW = datetime(2026, 12, 25, 9, 0, tzinfo=UTC)
PODS = "/api/v1/namespaces/kubeiq-node-checks/pods"
CRONJOBS = "/apis/batch/v1/namespaces/kubeiq-node-checks/cronjobs"
CRONJOB = {"metadata": {"name": "kube-bench"}, "spec": {"schedule": "17 1 * * *"}}
IMAGE = "docker.io/aquasec/kube-bench@sha256:" + "a" * 64  # made up; never pulled
PARAMS = {"cluster_id": CLUSTER}


def report() -> dict[str, Any]:
    return dict(json.loads((FIXTURES / "kube-bench.json").read_text()))


def node(name: str, control_plane: bool = False, provider: str = "") -> dict[str, Any]:
    labels = {"node-role.kubernetes.io/control-plane": ""} if control_plane else {}
    if provider == "gce":
        labels["cloud.google.com/gke-nodepool"] = "a"
    return {
        "metadata": {"name": name, "labels": labels},
        "spec": {"providerID": f"{provider}://x"} if provider else {},
    }


def pod(on: str, ago: timedelta = timedelta(hours=8), code: int = 0, name: str = "") -> Any:
    ended = {"exitCode": code, "finishedAt": (NOW - ago).isoformat()}
    return {
        "metadata": {"name": name or f"kube-bench-{on}"},
        "spec": {"nodeName": on},
        "status": {"containerStatuses": [{"state": {"terminated": ended}}]},
    }


class Cluster(FakeApi):
    """The API server's answers, and the logs of its pods."""

    def __init__(self) -> None:
        super().__init__()
        self.logs: dict[str, bytes | Exception] = {}
        self.read: list[tuple[str, str]] = []
        self.serve("/version", {"major": "1", "minor": "35", "gitVersion": "v1.35.2"})
        self.serve("/api/v1/nodes", [node("cp", True), node("w1")])
        self.serve(CRONJOBS, [CRONJOB])
        self.serve(PODS, [pod("cp"), pod("w1")])
        self.default = json.dumps(report()).encode()

    def get_log(self, _api: Any, namespace: str, name: str, container: str, most: int) -> bytes:
        self.read.append((namespace, name))
        answer = self.logs.get(name, self.default)
        if isinstance(answer, Exception):
            raise answer
        return answer[:most]


@pytest.fixture
def cluster(monkeypatch: pytest.MonkeyPatch) -> Iterator[Cluster]:
    fake = Cluster()
    monkeypatch.setattr(nodes, "get_json", fake.get_json)
    monkeypatch.setattr(nodes, "get_log", fake.get_log)
    yield fake


def collect() -> Any:
    return nodes.collect(None, NOW)  # type: ignore[arg-type]


# --- What it finds -----------------------------------------------------------------------------


def test_findings_for_each_node(cluster: Cluster) -> None:
    checks, result = collect()
    assert checks.state == "ok" and not checks.managed
    assert [(n.name, n.state, n.failed) for n in checks.nodes] == [("cp", "ok", 4), ("w1", "ok", 2)]
    assert checks.checked_at == NOW - timedelta(hours=8)
    found = {(f.target.name, f.checks[0].id) for f in result.findings}
    # The control plane's checks count on its own node only.
    assert found == {
        ("cp", "1.2.15"),
        ("cp", "1.2.16"),
        ("cp", "4.1.1"),
        ("cp", "4.1.9"),
        ("w1", "4.1.1"),
        ("w1", "4.1.9"),
    }
    assert all(f.target.namespace is None and f.category == "node" for f in result.findings)
    controls = {c.id: c for c in result.controls}
    assert (controls["4.1.1"].status, controls["4.1.1"].failed) == ("failed", 2)
    assert controls["4.2.1"].status == "passed" and controls["4.2.1"].severity == "high"
    assert (controls["4.1.3"].status, controls["4.1.3"].note) == ("skipped", nodes.MANUAL)
    # It is not given etcd's data, so what it says about that means nothing.
    assert controls["1.1.11"].note == nodes.NOT_GIVEN and controls["1.1.11"].status == "skipped"
    assert "5.1.1" not in controls  # Kubescape checks RBAC against the live cluster
    (framework,) = result.frameworks
    assert framework.name == nodes.FRAMEWORK and 0 < framework.score < 100


@pytest.mark.parametrize("provider", ["gce", "aws", "azure"])
def test_on_a_managed_cluster_the_control_plane_is_not_a_failure(
    cluster: Cluster, provider: str
) -> None:
    """Even when someone runs every target there and those checks fail for want of the files."""
    cluster.serve("/api/v1/nodes", [node("w1", provider=provider), node("w2", provider=provider)])
    cluster.serve(PODS, [pod("w1"), pod("w2")])
    checks, result = collect()
    assert checks.managed and {f.checks[0].id for f in result.findings} == {"4.1.1", "4.1.9"}
    (plane,) = [c for c in result.controls if c.id.startswith("1")]
    assert (plane.status, plane.note) == ("skipped", nodes.PROVIDER_RUNS_IT)


def test_a_node_without_a_result_is_said(cluster: Cluster) -> None:
    cluster.serve(PODS, [pod("w1")])
    checks, result = collect()
    assert [(n.name, n.state) for n in checks.nodes] == [("cp", "missing"), ("w1", "ok")]
    assert [c for c in result.controls if c.note == nodes.NO_CONTROL_PLANE]
    run = nodes.tool_run(checks, 1)
    assert run is not None and run.ok and "1 of 2 nodes has no" in run.notes[0]


def test_the_newest_run_of_a_node_counts(cluster: Cluster) -> None:
    old = pod("w1", timedelta(hours=40), name="old")
    cluster.serve(PODS, [pod("w1", name="new"), old, pod("gone")])
    collect()
    assert [name for _, name in cluster.read] == ["new"]  # nor one of a node that is gone


# --- When there is nothing to read -------------------------------------------------------------


def test_not_installed(cluster: Cluster) -> None:
    cluster.serve(PODS, [])
    cluster.serve(CRONJOBS, [])
    checks, result = collect()
    assert checks.state == "not_installed" and result is None
    assert nodes.tool_run(checks, 0) is None  # not a scanner that failed
    assert not nodes.status(None).installed  # type: ignore[arg-type]


def test_waiting_and_why(cluster: Cluster) -> None:
    cluster.serve(PODS, [])
    assert collect()[0].state == "waiting"
    stuck = pod("w1")
    stuck["status"]["containerStatuses"][0]["state"] = {"waiting": {"reason": "ErrImagePull"}}
    cluster.serve(PODS, [stuck])
    checks, _ = collect()
    assert checks.state == "waiting" and "ErrImagePull" in checks.note
    assert nodes.status(None).waiting == "ErrImagePull"  # type: ignore[arg-type]


def test_an_old_result_is_not_counted(cluster: Cluster) -> None:
    cluster.serve(PODS, [pod("cp", timedelta(days=5)), pod("w1", timedelta(days=9))])
    checks, result = collect()
    assert checks.state == "old" and result is None and cluster.read == []
    assert checks.nodes[0].finished_at == NOW - timedelta(days=5)
    # Beside a fresh one it is left out, and its node says so.
    cluster.serve(PODS, [pod("cp"), pod("w1", timedelta(days=9))])
    checks, result = collect()
    assert checks.state == "ok" and {f.target.name for f in result.findings} == {"cp"}


@pytest.mark.parametrize(
    ("log", "said"),
    [
        (b"", "no report"),
        (b"exec format error", "no report"),
        (b'{"Controls": [', "no report"),
        (b'{"Controls": []}', "not one of kube-bench's"),
        (b'{"Controls": "x"}', "not one of kube-bench's"),
        (b'{"Controls": [{"node_type": "node", "tests": null}]}', "no checks"),
        (b"[" * 200_000, "no report"),
        (b'{"a":' * 100_000 + b"1" + b"}" * 100_000, "not one of kube-bench's"),
        (b" " * (nodes.MAX_REPORT + 1), "larger than"),
        (ApiException(status=403), "may not read its log"),
        (ApiException(status=400), "could not be read"),
    ],
)
def test_a_log_that_is_no_report(cluster: Cluster, log: bytes | Exception, said: str) -> None:
    cluster.serve("/api/v1/nodes", [node("w1")])
    cluster.logs["kube-bench-w1"] = log
    checks, result = collect()
    assert checks.state == "unreadable" and result is None and said in checks.note
    run = nodes.tool_run(checks, 0)
    assert run is not None and not run.ok


def test_a_run_that_failed_and_a_role_that_may_not_look(cluster: Cluster) -> None:
    cluster.serve(PODS, [pod("cp", code=1), pod("w1", code=1)])
    assert "ended with code 1" in collect()[0].note
    cluster.refuse(PODS)
    checks, result = collect()
    assert checks.state == "unknown" and "may not read" in checks.note and result is None


def test_a_report_for_a_version_kube_bench_guessed(cluster: Cluster) -> None:
    """It runs without a network or a token. Not told the version, the real one assumes 1.18 and
    checks a cluster of today against a benchmark of 2020. Told, it still prints the warning."""
    warning = (
        b"Warning: Kubernetes version was not auto-detected because kubectl could not connect to "
        b"the Kubernetes server. Assuming default version 1.18\n"
    )
    cluster.serve("/api/v1/nodes", [node("w1")])
    guessed = report()
    guessed["Controls"][0] |= {"version": "cis-1.6", "detected_version": "1.18"}
    cluster.logs["kube-bench-w1"] = warning * 2 + json.dumps(guessed).encode()
    checks, result = collect()
    assert checks.state == "unreadable" and result is None and "install command" in checks.note
    guessed["Controls"][0] |= {"version": "cis-2.0", "detected_version": "none"}
    cluster.logs["kube-bench-w1"] = warning * 2 + json.dumps(guessed).encode()
    checks, _ = collect()
    assert checks.state == "ok" and checks.nodes[0].benchmark == "cis-2.0"


@pytest.mark.parametrize(
    ("said", "version"),
    [({"major": "1", "minor": "35"}, "1.35"), ({"major": "1", "minor": "33+"}, "1.33")],
)
def test_the_install_command_names_the_version(
    cluster: Cluster, said: dict[str, Any], version: str
) -> None:
    cluster.serve("/version", said)
    command = nodes.install_command(None, IMAGE)  # type: ignore[arg-type]
    assert f'"--version", "{version}"' in command
    cluster.serve("/version", {"major": "1", "minor": '", "--config'})
    with pytest.raises(ValueError, match="which Kubernetes version"):
        nodes.install_command(None, IMAGE)  # type: ignore[arg-type]


def test_a_hostile_report(cluster: Cluster) -> None:
    """Its author may choose every word, but not the node, the size, or what is shown of it."""
    bad = report()
    bad["Controls"][0]["version"] = "x" * 5000
    results = bad["Controls"][3]["tests"][0]["results"]
    results[0] |= {
        "test_desc": "Ensure\x1b[31m \u202epassword=hunter2hunter2 \x00" + "y" * 5000,
        "remediation": "curl -H 'Authorization: Bearer abcdefghijklmnop' x\n" * 500,
        "actual_value": "PRIVATE-FROM-THE-NODE",
        "nodeName": "another-node",
    }
    results += [
        {"test_number": "../../etc", "status": "FAIL"},
        {"test_number": "4.9.9", "status": "<script>"},
        {"test_number": "4.1.1", "test_desc": "a second one", "status": "PASS"},
    ]
    cluster.logs["kube-bench-w1"] = b"W1225 a warning\n" + json.dumps(bad).encode() + b"\nbye"
    cluster.serve("/api/v1/nodes", [node("w1")])
    checks, result = collect()
    assert checks.state == "ok" and len(checks.nodes[0].benchmark) == 60
    text = result.model_dump_json()
    for secret in ("hunter2", "abcdefghijklmnop", "PRIVATE-FROM", "\\u001b", "\u202e", "../"):
        assert secret not in text, secret
    found = next(f for f in result.findings if f.checks[0].id == "4.1.1")
    assert found.target.name == "w1" and len(found.title) <= 300 and len(found.remediation) <= 1500

    results += [{"test_number": f"9.{i // 900}.{i % 900}", "status": "PASS"} for i in range(1500)]
    cluster.logs["kube-bench-w1"] = json.dumps(bad).encode()
    assert "more than 1000" in collect()[0].note


# --- The manifest ------------------------------------------------------------------------------


def documents(**kw: Any) -> dict[str, Any]:
    text = nodes.manifest(
        kw.pop("image", IMAGE),
        kw.pop("nodes", 3),
        kw.pop("managed", False),
        kw.pop("version", "1.35"),
        **kw,
    )
    return {d["kind"]: d for d in yaml.safe_load_all(text)}


def test_kubeiq_serves_the_published_manifest() -> None:
    assert nodes.MANIFEST.read_text() == (ROOT / "deploy" / "kube-bench.yaml").read_text()


def test_the_manifest_asks_for_no_more_than_it_needs() -> None:
    docs = documents()
    job = docs["CronJob"]["spec"]["jobTemplate"]["spec"]
    assert (job["completions"], job["parallelism"]) == (3, 3)
    spec = job["template"]["spec"]
    assert spec["hostPID"] and not spec.get("hostNetwork") and not spec.get("hostIPC")
    assert spec["automountServiceAccountToken"] is False
    assert docs["ServiceAccount"]["automountServiceAccountToken"] is False
    assert not {"Role", "ClusterRole", "RoleBinding", "ClusterRoleBinding"} & docs.keys()
    assert docs["NetworkPolicy"]["spec"] == {
        "podSelector": {},
        "policyTypes": ["Ingress", "Egress"],
    }
    (container,) = spec["containers"]
    context = container["securityContext"]
    assert context["privileged"] is False and context["allowPrivilegeEscalation"] is False
    assert context["capabilities"] == {"drop": ["ALL"], "add": ["DAC_READ_SEARCH"]}
    assert container["image"] == IMAGE
    mounts = {m["name"]: m for m in container["volumeMounts"]}
    for volume in spec["volumes"]:
        if "hostPath" in volume:
            assert mounts[volume["name"]]["readOnly"] is True
            assert volume["hostPath"]["path"] not in ("/", "/var", "/etc", "/var/lib")
            assert "etcd" not in volume["hostPath"]["path"] and "sock" not in str(volume)
    names = {d["metadata"].get("namespace", d["metadata"]["name"]) for d in docs.values()}
    assert names == {get_settings().node_checks_namespace}


def test_the_manifest_fits_the_cluster() -> None:
    def job(**kw: Any) -> Any:
        return documents(**kw)["CronJob"]["spec"]["jobTemplate"]["spec"]["template"]["spec"]

    assert job()["containers"][0]["args"] == ["run", "--version", "1.35", "--json"]
    managed = job(managed=True, gke=True)
    args = ["run", "--version", "1.35", "--targets", "node", "--json"]
    assert managed["containers"][0]["args"] == args
    assert "/home/kubernetes" in str(managed) and "/home/kubernetes" not in str(job())
    # Kubernetes refuses the placeholder, so forgetting it starts nothing.
    assert nodes.IMAGE_PLACEHOLDER in nodes.manifest(None, 1, False, "1.35")


@pytest.mark.parametrize(
    "image",
    [
        "aquasec/kube-bench:v0.11",
        "aquasec/kube-bench:latest",
        IMAGE[:-1],
        IMAGE + "\n      privileged: true",
        "x'; rm -rf /; '" + IMAGE,
        "EOF\nkubectl",
    ],
)
def test_only_an_image_with_a_digest(image: str) -> None:
    assert not nodes.valid_image(image)


# --- The API and the scan ----------------------------------------------------------------------


def _save(checks: Any, result: Any) -> None:
    async def run() -> None:
        from kubeiq.db.session import get_sessionmaker

        async with get_sessionmaker()() as session:
            scan = service.SecurityScan(cluster_id=CLUSTER, started_by="admin")
            session.add(scan)
            await session.commit()
        run_ = nodes.tool_run(checks, 1)
        await service.save(scan.id, result, [run_], {}, None, checks)

    asyncio.run(run())


def test_nodes_are_for_those_who_may_see_the_cluster(
    client: TestClient, cluster: Cluster, monkeypatch: pytest.MonkeyPatch
) -> None:
    viewer = _viewer(client, ["shop"])
    monkeypatch.setattr(ClusterRegistry, "api_client", lambda self, cluster_id: None)
    empty = client.get("/api/v1/security/nodes", params=PARAMS).json()
    assert empty["scan"] is None and empty["now"]["installed"] and empty["now"]["reported"] == 2
    _save(*collect())
    out = client.get("/api/v1/security/nodes", params=PARAMS).json()
    assert out["scan"]["state"] == "ok" and out["namespace"] == "kubeiq-node-checks"
    install = client.get("/api/v1/security/nodes/install", params=PARAMS | {"image": IMAGE}).json()
    assert install["complete"] and install["command"].startswith("kubectl apply -f - <<'EOF'\n")
    assert install["command"].endswith("\nEOF") and IMAGE in install["command"]
    bad = client.get("/api/v1/security/nodes/install", params=PARAMS | {"image": "x:latest"})
    assert bad.status_code == 422

    assert len(client.get("/api/v1/security/findings", params=PARAMS).json()) == 6
    for path in ("nodes", "nodes/install"):
        assert viewer.get(f"/api/v1/security/{path}", params=PARAMS).status_code == 403
        assert TestClient(client.app).get(f"/api/v1/security/{path}").status_code == 401
    assert viewer.get("/api/v1/security/findings", params=PARAMS).json() == []
    overview = viewer.get("/api/v1/security/overview", params=PARAMS)
    assert "kube-bench" not in overview.text and "w1" not in overview.text


def test_a_cluster_that_is_down_still_shows_the_last_result(
    client: TestClient, cluster: Cluster, monkeypatch: pytest.MonkeyPatch
) -> None:
    client.post("/api/v1/settings/kubeconfigs", json={"name": "staging", "content": KUBECONFIG})
    monkeypatch.setattr(ClusterRegistry, "api_client", lambda self, cluster_id: None)
    _save(*collect())

    def down(*_: Any) -> Any:
        raise ConnectionError("no route")

    monkeypatch.setattr(nodes, "get_json", down)
    out = client.get("/api/v1/security/nodes", params=PARAMS).json()
    assert out["scan"]["state"] == "ok" and out["now"] is None and out["problem"]


def test_the_model_is_not_asked_to_fix_a_node() -> None:
    found = Finding(
        key="k",
        title="t",
        severity="medium",
        category="node",
        target=Target(kind="Node", name="w1"),
        checks=[],
    )
    with pytest.raises(ValueError, match="on the node"):
        asyncio.run(ai.fix(None, None, found))  # type: ignore[arg-type]
