"""The release gate: every workload in ``examples/broken-workloads`` gets the right root cause
and a working fix, with no AI model, on a real cluster.

It runs only when ``KUBEIQ_E2E_KUBECONFIG`` points at a kubeconfig, and only against a local
cluster (kind, minikube, k3d): it creates and changes workloads.

    kind create cluster --name kubeiq-e2e --kubeconfig /tmp/kubeiq-e2e.kubeconfig
    KUBEIQ_E2E_KUBECONFIG=/tmp/kubeiq-e2e.kubeconfig uv run pytest tests/e2e -v

``KUBEIQ_E2E_REPORT`` names a file that receives the results as JSON (the Scorecard reads it).
"""

import asyncio
import json
import os
import re
import subprocess
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import pytest
import yaml
from kubernetes import config as k8s_config
from kubernetes.client import ApiClient, Configuration

from kubeiq.agent.diagnosis import Diagnosis, DiagnosisReport
from kubeiq.agent.service import diagnose
from kubeiq.collectors.models import Scope
from kubeiq.core.config import Settings
from kubeiq.detectors.commands import is_fix

KUBECONFIG = os.environ.get("KUBEIQ_E2E_KUBECONFIG", "")
EXAMPLES = Path(__file__).resolve().parents[3] / "examples" / "broken-workloads"
EXPECTED = yaml.safe_load((EXAMPLES / "expected.yaml").read_text())
NAMESPACE: str = EXPECTED["namespace"]
SCENARIOS: list[dict[str, Any]] = EXPECTED["scenarios"]
LOCAL_HOSTS = {
    "127.0.0.1",
    "localhost",
    "::1",
    "host.docker.internal",
    "kubernetes.docker.internal",
}
SETTLE_SECONDS = 300
RECOVER_SECONDS = 330  # a crash loop waits up to five minutes before its next try

pytestmark = pytest.mark.skipif(not KUBECONFIG, reason="KUBEIQ_E2E_KUBECONFIG is not set")


def sh(command: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    """Run a command the way a user would paste it, against the test cluster only."""
    env = {**os.environ, "KUBECONFIG": KUBECONFIG}
    result = subprocess.run(  # noqa: S602 - the commands under test are shell pipelines
        command, shell=True, env=env, capture_output=True, text=True, timeout=180
    )
    if check and result.returncode != 0:
        pytest.fail(f"Command failed ({result.returncode}): {command}\n{result.stderr.strip()}")
    return result


def apply(path: Path) -> None:
    """A quota that is a moment old may not count yet. Then every pod is let in and nothing is
    broken, so wait for it before its workload comes."""
    for doc in yaml.safe_load_all(path.read_text()):
        if doc["kind"] == "ResourceQuota":
            name, namespace = doc["metadata"]["name"], doc["metadata"]["namespace"]
            sh(f"kubectl apply -f - <<'EOF'\n{yaml.safe_dump(doc)}EOF")
            sh(
                f"kubectl wait resourcequota/{name} -n {namespace} --timeout=60s "
                "--for=jsonpath='{.status.used}'"
            )
    sh(f"kubectl apply -f {path}")


def state(workload: str) -> str:
    """What the cluster says about it, for a failure nobody can look at any more."""
    name = workload.rsplit("/", 1)[-1]
    listed = sh(
        f"kubectl get deployments,replicasets,pods,resourcequotas,events -n {NAMESPACE} -o wide",
        check=False,
    ).stdout
    return "\n".join(x for x in listed.splitlines() if name in x or "resourcequota/" in x)[:4000]


def scan() -> DiagnosisReport:
    configuration = Configuration()
    k8s_config.load_kube_config(config_file=KUBECONFIG, client_configuration=configuration)
    scope = Scope(cluster_id="e2e", namespace=NAMESPACE)
    settings = Settings(llm_model=None)
    return asyncio.run(diagnose(ApiClient(configuration), scope, settings, llm=None))


def by_workload(report: DiagnosisReport) -> dict[str, Diagnosis]:
    return {d.incident_id: d for d in report.diagnoses}


def matches(diagnosis: Diagnosis | None, scenario: dict[str, Any]) -> bool:
    return (
        diagnosis is not None
        and diagnosis.title.endswith(f": {scenario['type']}")
        and re.search(scenario["root_cause"], diagnosis.root_cause) is not None
    )


@pytest.fixture(scope="module")
def cluster() -> None:
    configuration = Configuration()
    k8s_config.load_kube_config(config_file=KUBECONFIG, client_configuration=configuration)
    host = urlsplit(configuration.host).hostname or ""
    if host not in LOCAL_HOSTS:
        pytest.fail(f"Refusing to run against {host}: this test changes workloads. Use kind")
    sh(f"kubectl delete namespace {NAMESPACE} --ignore-not-found --wait=true")
    sh(f"kubectl apply -f {EXAMPLES}/00-namespace.yaml")
    for scenario in SCENARIOS:
        apply(EXAMPLES / scenario["file"])


@pytest.fixture(scope="module")
def found(cluster: None) -> dict[str, Diagnosis]:
    """Scan until every failure has shown itself (a crash loop needs a few restarts)."""
    deadline = time.monotonic() + SETTLE_SECONDS
    started = time.monotonic()
    while True:
        diagnoses = by_workload(scan())
        if all(matches(diagnoses.get(s["workload"]), s) for s in SCENARIOS):
            break
        if time.monotonic() > deadline:
            break  # the tests below say which scenario is wrong
        time.sleep(10)
    results["settle_seconds"] = round(time.monotonic() - started)
    return diagnoses


results: dict[str, Any] = {"scenarios": {}}


@pytest.fixture(scope="module", autouse=True)
def _report() -> Any:
    yield
    if path := os.environ.get("KUBEIQ_E2E_REPORT"):
        Path(path).write_text(json.dumps(results, indent=2) + "\n")


def test_every_example_file_has_an_expectation() -> None:
    files = {p.name for p in EXAMPLES.glob("*.yaml")} - {"00-namespace.yaml", "expected.yaml"}
    assert files == {s["file"] for s in SCENARIOS}


@pytest.mark.parametrize("scenario", SCENARIOS, ids=lambda s: s["file"].removesuffix(".yaml"))
def test_root_cause_and_command_without_a_model(
    scenario: dict[str, Any], found: dict[str, Diagnosis]
) -> None:
    diagnosis = found.get(scenario["workload"])
    entry = results["scenarios"].setdefault(scenario["file"], {"workload": scenario["workload"]})
    entry["found"] = False
    assert diagnosis is not None, (
        f"No diagnosis for {scenario['workload']}: {sorted(found)}\n{state(scenario['workload'])}"
    )
    entry.update(root_cause=diagnosis.root_cause, source=diagnosis.source)
    assert diagnosis.source == "rules"
    assert diagnosis.title.endswith(f": {scenario['type']}"), diagnosis.title
    assert re.search(scenario["root_cause"], diagnosis.root_cause), diagnosis.root_cause
    assert diagnosis.commands, "A diagnosis needs a command"
    first = diagnosis.commands[0]
    entry["command"] = first
    assert re.search(scenario["command"], first), first
    assert is_fix(first), f"The first command must be the fix, not a look: {first}"
    entry["found"] = True


@pytest.mark.parametrize("scenario", SCENARIOS, ids=lambda s: s["file"].removesuffix(".yaml"))
def test_the_fix_works(scenario: dict[str, Any], found: dict[str, Diagnosis]) -> None:
    diagnosis = found.get(scenario["workload"])
    if not matches(diagnosis, scenario):
        pytest.skip("Not diagnosed; see the root cause test")
    assert diagnosis is not None
    entry = results["scenarios"].setdefault(scenario["file"], {})
    entry["fixed"] = False
    for command in [c for c in diagnosis.commands if is_fix(c)]:
        if re.match(r"kubectl edit\b", command):
            # A person finishes this one in an editor: check it opens the right object.
            sh(command.replace("kubectl edit", "kubectl get", 1))
            for step in scenario.get("then", []):
                sh(step)
            continue
        for placeholder, value in (scenario.get("values") or {}).items():
            command = command.replace(placeholder, value)
        assert not re.search(r"<[a-z][a-z0-9-]*>", command), f"Unfilled placeholder: {command}"
        sh(command)
    if scenario["after_fix"] == "runs":
        entry["fixed"] = "runs"
        return
    deadline = time.monotonic() + RECOVER_SECONDS
    while scenario["workload"] in (left := by_workload(scan())):
        if time.monotonic() > deadline:
            now = left[scenario["workload"]]
            pytest.fail(f"Still failing after the fix: {now.title}: {now.root_cause}")
        time.sleep(8)
    for check in diagnosis.verify:
        if "| grep" not in check:
            sh(check)
    entry["fixed"] = True
