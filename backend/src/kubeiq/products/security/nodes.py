"""Node checks: the CIS Benchmark's checks of files and processes on the nodes, by kube-bench.

kube-bench has to run on the nodes and see their files, so KubeiQ does not start it. An admin
installs ``deploy/kube-bench.yaml`` once; KubeiQ reads what each pod printed, with the permission to
read pod logs it already has. A log is untrusted: whoever may create pods in that namespace can
write one. So it is limited in size, checked, cleaned and redacted, and the node's name comes from
Kubernetes, never from the log.
"""

import json
import re
import time
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Literal

from kubernetes.client import ApiClient
from kubernetes.client.exceptions import ApiException
from pydantic import BaseModel, Field, ValidationError

from kubeiq.core.config import get_settings
from kubeiq.core.k8s import get_json, get_log
from kubeiq.products.security.models import (
    Check,
    Control,
    Finding,
    Framework,
    NodeChecks,
    NodeResult,
    ScanResult,
    Severity,
    Target,
    ToolRun,
)
from kubeiq.security.text import clean

FRAMEWORK = "CIS Nodes"
SELECTOR = "app.kubernetes.io/name=kube-bench"
CONTAINER = "kube-bench"
CRONJOB = "kube-bench"
MANIFEST = Path(__file__).parent / "assets" / "kube-bench.yaml"
MAX_REPORT = 4 * 1024 * 1024  # one node's report is about 200 KB
MAX_CHECKS = 1000  # per report; the benchmarks have about 130
MAX_NODES = 100
SECONDS = 90  # for all the logs of one scan
# It runs once a day. A result from before two missed runs says little about the node today.
TOO_OLD = timedelta(days=3)

# kube-bench says this when it cannot ask the cluster, which the manifest does not let it do.
_ASSUMED = b"Assuming default version"
_ID = re.compile(r"\d{1,3}(?:\.\d{1,3}){1,4}")
_IMAGE = re.compile(r"[a-z0-9][a-z0-9._:/-]{1,250}@sha256:[0-9a-f]{64}")
IMAGE_PLACEHOLDER = "<kube-bench-image>@sha256:<digest>"
_CONTROL_PLANE_LABELS = ("node-role.kubernetes.io/control-plane", "node-role.kubernetes.io/master")
_CONTROL_PLANE = {"master", "etcd", "controlplane"}  # kube-bench's names for those sections
# kube-bench has no severities. These let someone in without a password or read what is sent.
_SERIOUS = re.compile(
    r"anonymous|authorization-mode|AlwaysAllow|read-only-port|client-ca|client-cert|insecure|"
    r"cert-file|token-auth",
    re.I,
)
# The manifest does not give kube-bench etcd's data: it holds every Secret of the cluster.
_ETCD_DATA = re.compile(r"etcd data directory", re.I)
PROVIDER_RUNS_IT = "Not checked: the cloud provider runs the control plane"
NO_CONTROL_PLANE = "Not checked: no control plane node has a result"
NOT_GIVEN = "Not checked: kube-bench is not given etcd's data, which holds every Secret"
MANUAL = "Needs a person to judge"


# --- The report ----------------------------------------------------------------------------------


class ReportError(ValueError):
    """Why a report cannot be used, in plain words."""


class _Result(BaseModel):
    test_number: str
    test_desc: str = ""
    remediation: str = ""
    status: str


class _Section(BaseModel):
    results: list[_Result] | None = None


class _Controls(BaseModel):
    version: str = ""
    detected_version: str = ""  # "none" when it was told the version
    node_type: str = ""
    tests: list[_Section] | None = None


class _Report(BaseModel):
    Controls: list[_Controls] = Field(min_length=1, max_length=20)


@dataclass
class Checked:
    """One check on one node."""

    id: str
    name: str
    remediation: str
    status: Literal["passed", "failed", "manual"]
    control_plane: bool


@dataclass
class Report:
    benchmark: str
    checks: list[Checked] = field(default_factory=list)


_STATUS: dict[str, Literal["passed", "failed", "manual"]] = {
    "PASS": "passed",
    "FAIL": "failed",
    "WARN": "manual",
    "INFO": "manual",
}


def _document(raw: bytes) -> Any:
    """The JSON in a log. kube-bench's warnings can be on the lines around it."""
    text = raw.decode("utf-8", "replace").strip()
    candidates = [text] + [line for line in text.splitlines()[:200] if line.startswith("{")]
    for candidate in candidates:
        if not candidate.startswith("{"):
            continue
        try:
            return json.loads(candidate)
        except RecursionError as exc:
            raise ReportError("Its report is not one of kube-bench's") from exc
        except ValueError:
            continue
    raise ReportError("It printed no report that can be read")


def parse(raw: bytes) -> Report:
    if len(raw) > MAX_REPORT:
        raise ReportError(f"Its report is larger than {MAX_REPORT // 1024 // 1024} MB")
    try:
        document = _Report.model_validate(_document(raw))
    except ValidationError as exc:
        raise ReportError("Its report is not one of kube-bench's") from exc
    if _ASSUMED in raw and document.Controls[0].detected_version not in ("", "none"):
        raise ReportError(
            "kube-bench was not told the Kubernetes version and used an old benchmark. Run the "
            "install command again"
        )
    report = Report(benchmark=clean(document.Controls[0].version, 60) or "unknown")
    seen: set[str] = set()
    for controls in document.Controls:
        if controls.node_type == "policies":
            continue  # RBAC and pod settings: Kubescape checks those against the live cluster
        for result in (r for section in controls.tests or [] for r in section.results or []):
            status = _STATUS.get(result.status.upper())
            if status is None or not _ID.fullmatch(result.test_number):
                continue
            if result.test_number in seen:
                continue
            if len(seen) >= MAX_CHECKS:
                raise ReportError(f"Its report has more than {MAX_CHECKS} checks")
            seen.add(result.test_number)
            name = clean(result.test_desc, 300) or result.test_number
            report.checks.append(
                Checked(
                    id=result.test_number,
                    name=name,
                    remediation=clean(result.remediation, 1500, lines=True),
                    status="manual" if _ETCD_DATA.search(name) else status,
                    control_plane=controls.node_type in _CONTROL_PLANE,
                )
            )
    if not report.checks:
        raise ReportError("Its report has no checks in it")
    return report


# --- The cluster ---------------------------------------------------------------------------------


class NodeStatus(BaseModel):
    """What is installed right now, without reading any result."""

    installed: bool
    suspended: bool = False
    schedule: str | None = None  # the CronJob's, in the cluster's time zone (usually UTC)
    last_finished_at: datetime | None = None
    nodes: int = 0  # in the cluster
    reported: int = 0  # with a finished run
    waiting: str | None = None  # why a pod has not started


@dataclass
class _Pod:
    name: str
    node: str
    finished_at: datetime | None
    problem: str | None = None


@dataclass
class _Found:
    nodes: list[dict[str, Any]]
    cronjob: dict[str, Any] | None
    done: dict[str, _Pod]  # node -> its newest finished pod
    waiting: str | None

    @property
    def names(self) -> list[str]:
        return [n["metadata"]["name"] for n in self.nodes]

    @property
    def control_plane(self) -> set[str]:
        return {
            n["metadata"]["name"]
            for n in self.nodes
            if any(k in (n["metadata"].get("labels") or {}) for k in _CONTROL_PLANE_LABELS)
        }

    @property
    def managed(self) -> bool:
        """GKE, EKS, AKS and others show no control plane node: the provider runs it."""
        return bool(self.nodes) and not self.control_plane


def _time(value: Any) -> datetime | None:
    try:
        when = datetime.fromisoformat(str(value))
    except ValueError:
        return None
    return when if when.tzinfo else when.replace(tzinfo=UTC)


def _look(api: ApiClient) -> _Found:
    namespace = get_settings().node_checks_namespace
    nodes = get_json(api, "/api/v1/nodes", [("limit", "1000")]).get("items") or []
    cronjobs = get_json(
        api, f"/apis/batch/v1/namespaces/{namespace}/cronjobs", [("labelSelector", SELECTOR)]
    )
    pods = get_json(
        api,
        f"/api/v1/namespaces/{namespace}/pods",
        [("labelSelector", SELECTOR), ("limit", "1000")],
    )
    done: dict[str, _Pod] = {}
    waiting: str | None = None
    for pod in pods.get("items") or []:
        node = (pod.get("spec") or {}).get("nodeName") or ""
        status = pod.get("status") or {}
        container: dict[str, Any] = next(iter(status.get("containerStatuses") or []), {})
        state = container.get("state") or {}
        ended = state.get("terminated")
        if ended is None:
            reason = (state.get("waiting") or {}).get("reason")
            if reason and reason not in ("ContainerCreating", "PodInitializing"):
                waiting = clean(reason, 60)
            continue
        found = _Pod(pod["metadata"]["name"], node, _time(ended.get("finishedAt")))
        if ended.get("exitCode"):
            found.problem = f"kube-bench ended with code {int(ended['exitCode'])}"
        old = done.get(node)
        if node and (
            old is None
            or (found.finished_at or datetime.min.replace(tzinfo=UTC))
            > (old.finished_at or datetime.min.replace(tzinfo=UTC))
        ):
            done[node] = found
    items = cronjobs.get("items") or []
    return _Found(nodes, items[0] if items else None, done, waiting)


def status(api: ApiClient) -> NodeStatus:
    found = _look(api)
    spec = (found.cronjob or {}).get("spec") or {}
    names = set(found.names)
    ends = [p.finished_at for p in found.done.values() if p.finished_at]
    return NodeStatus(
        installed=found.cronjob is not None or bool(found.done),
        suspended=bool(spec.get("suspend")),
        schedule=clean(spec["schedule"], 60) if spec.get("schedule") else None,
        last_finished_at=max(ends, default=None),
        nodes=len(names),
        reported=len(names & set(found.done)),
        waiting=found.waiting,
    )


def _result(api: ApiClient, pod: _Pod, now: datetime) -> tuple[NodeResult, Report | None]:
    result = NodeResult(name=pod.node, state="unreadable", finished_at=pod.finished_at)
    if pod.finished_at is not None and now - pod.finished_at > TOO_OLD:
        result.state, result.note = "old", "Its last result is too old to count"
        return result, None
    if pod.problem:
        result.note = pod.problem
        return result, None
    try:
        namespace = get_settings().node_checks_namespace
        report = parse(get_log(api, namespace, pod.name, CONTAINER, MAX_REPORT + 1))
    except ReportError as exc:
        result.note = str(exc)
        return result, None
    except ApiException as exc:
        refused = exc.status in (401, 403)
        result.note = "KubeiQ may not read its log" if refused else "Its log could not be read"
        return result, None
    result.state, result.benchmark = "ok", report.benchmark
    return result, report


def collect(api: ApiClient, now: datetime | None = None) -> tuple[NodeChecks, ScanResult | None]:
    """What kube-bench found, node by node. The scan's result is None when there is nothing to
    use, and the state says why."""
    now = now or datetime.now(UTC)
    try:
        found = _look(api)
    except ApiException as exc:
        why = (
            "KubeiQ may not read nodes, or pods and CronJobs in the namespace of the node checks"
            if exc.status in (401, 403)
            else "KubeiQ could not see whether kube-bench is installed"
        )
        return NodeChecks(state="unknown", note=why), None
    checks = NodeChecks(state="not_installed", managed=found.managed)
    if found.cronjob is None and not found.done:
        return checks, None

    started = time.monotonic()
    reports: dict[str, Report] = {}
    for index, name in enumerate(sorted(found.names)):
        pod = found.done.get(name)
        if pod is None:
            checks.nodes.append(NodeResult(name=name, state="missing", note="No result yet"))
            continue
        if index >= MAX_NODES or time.monotonic() - started > SECONDS:
            note = f"Left out: KubeiQ reads at most {MAX_NODES} nodes, for {SECONDS} seconds"
            checks.nodes.append(NodeResult(name=name, state="missing", note=note))
            continue
        result, report = _result(api, pod, now)
        checks.nodes.append(result)
        if report is not None:
            # On a node without a control plane those checks fail for want of the files.
            if name not in found.control_plane:
                report.checks = [c for c in report.checks if not c.control_plane]
            reports[name] = report
            counts = Counter(c.status for c in report.checks)
            result.passed, result.failed = counts["passed"], counts["failed"]
            result.manual = counts["manual"]
    if not reports:
        states = {n.state for n in checks.nodes}
        checks.state = (
            "old" if "old" in states else "unreadable" if "unreadable" in states else "waiting"
        )
        if checks.state == "waiting" and found.waiting:
            checks.note = f"Its pod is not starting: {found.waiting}"
        elif checks.state == "unreadable":
            checks.note = next(n.note for n in checks.nodes if n.state == "unreadable")
        return checks, None
    checks.state = "ok"
    used = [n.finished_at for n in checks.nodes if n.state == "ok" and n.finished_at]
    checks.checked_at = min(used, default=None)
    everything = {c.id: c for r in reports.values() for c in r.checks}
    return checks, _merge(reports, everything, found.managed)


def _severity(check: Checked) -> Severity:
    return "high" if _SERIOUS.search(check.name) else "medium"


def _merge(reports: dict[str, Report], known: dict[str, Checked], managed: bool) -> ScanResult:
    result = ScanResult()
    ids = sorted(known, key=lambda i: [int(part) for part in i.split(".")])
    by_node = {node: {c.id: c for c in report.checks} for node, report in reports.items()}
    for check_id in ids:
        check = known[check_id]
        on = {node: checks[check_id] for node, checks in by_node.items() if check_id in checks}
        failed = [n for n, c in on.items() if c.status == "failed"]
        passed = [n for n, c in on.items() if c.status == "passed"]
        why = NOT_GIVEN if _ETCD_DATA.search(check.name) else MANUAL
        result.controls.append(
            Control(
                framework=FRAMEWORK,
                id=check_id,
                name=check.name,
                severity=_severity(check),
                status="failed" if failed else "passed" if passed else "skipped",
                passed=len(passed),
                failed=len(failed),
                note=None if failed or passed else why,
            )
        )
        result.findings += [
            Finding(
                key=f"kube-bench:{check_id}:{node}",
                title=check.name,
                severity=_severity(check),
                category="node",
                target=Target(kind="Node", name=node),
                checks=[
                    Check(tool="kube-bench", id=check_id, name=check.name, frameworks=[FRAMEWORK])
                ],
                description="kube-bench found this on the node, against the CIS Benchmark "
                f"{reports[node].benchmark}. It is a setting of the node itself, so it is changed "
                "there, or in the node image or pool, and not in Kubernetes.",
                remediation=on[node].remediation,
            )
            for node in failed
        ]
    if managed or not any(c.control_plane for c in known.values()):
        result.controls.append(
            Control(
                framework=FRAMEWORK,
                id="1-3",
                name="Control plane: API server, controller manager, scheduler and etcd",
                severity="medium",
                status="skipped",
                note=PROVIDER_RUNS_IT if managed else NO_CONTROL_PLANE,
            )
        )
    done = Counter(c.status for c in result.controls)
    judged = done["passed"] + done["failed"]
    result.frameworks.append(
        Framework(
            name=FRAMEWORK,
            score=round(100 * done["passed"] / judged, 1) if judged else 0,
            passed=done["passed"],
            failed=done["failed"],
            skipped=done["skipped"],
        )
    )
    return result


def tool_run(checks: NodeChecks, seconds: float) -> ToolRun | None:
    """How it went, for the list of scanners. None when kube-bench is not installed."""
    if checks.state in ("not_installed", "unknown"):
        return None
    said = {
        "waiting": "It has not finished a run yet",
        "old": "Its results are too old to count",
        "unreadable": "Its results could not be read",
    }
    benchmarks = sorted({n.benchmark for n in checks.nodes if n.benchmark})
    without = Counter(n.state for n in checks.nodes if n.state != "ok")
    notes = []
    if checks.state == "ok" and (lost := sum(without.values())):
        notes.append(
            f"{lost} of {len(checks.nodes)} nodes {'has' if lost == 1 else 'have'} no kube-bench "
            "result that can be used. See Node Checks under Compliance"
        )
    return ToolRun(
        tool="kube-bench",
        version=", ".join(benchmarks),
        ok=checks.state == "ok",
        seconds=round(seconds, 1),
        error=None if checks.state == "ok" else checks.note or said[checks.state],
        notes=notes,
    )


# --- Installing it -------------------------------------------------------------------------------


def _providers(nodes: Iterable[dict[str, Any]]) -> set[str]:
    found = set()
    for node in nodes:
        provider = str((node.get("spec") or {}).get("providerID") or "").partition(":")[0]
        labels = (node.get("metadata") or {}).get("labels") or {}
        if any(k.startswith("cloud.google.com/gke") for k in labels):
            provider = "gke"
        found.add(provider)
    return found


def valid_image(image: str) -> bool:
    return bool(_IMAGE.fullmatch(image))


def _version(api: ApiClient) -> str:
    """The cluster's Kubernetes version as kube-bench wants it: "1.35"."""
    said = get_json(api, "/version")
    minor = re.match(r"\d+", str(said.get("minor") or ""))  # some providers say "35+"
    if not str(said.get("major") or "").isdecimal() or minor is None:
        raise ValueError("The cluster did not say which Kubernetes version it runs")
    return f"{int(said['major'])}.{int(minor[0])}"


def manifest(image: str | None, nodes: int, managed: bool, version: str, gke: bool = False) -> str:
    """The manifest for one cluster. ``image`` must name a digest (``valid_image``); without one
    the placeholder stays, which Kubernetes refuses. ``version`` picks the benchmark."""
    text = MANIFEST.read_text()
    args = json.dumps(
        ["run", "--version", version, *(["--targets", "node"] if managed else []), "--json"]
    )
    text = text.replace("KUBE_BENCH_IMAGE", image or IMAGE_PLACEHOLDER)
    text = text.replace("KUBE_BENCH_ARGS", args)
    text = text.replace("NODE_COUNT", str(max(nodes, 1)))
    text = text.replace("NODE_CHECKS_NAMESPACE", get_settings().node_checks_namespace)
    kept = []
    for line in text.splitlines():
        if line.startswith("#"):
            continue  # the notes on filling it in by hand
        if line.rstrip().endswith("# GKE"):
            if not gke:
                continue
            line = line.rstrip().removesuffix("# GKE").rstrip()
        kept.append(line)
    return "\n".join(kept).strip() + "\n"


def install_command(api: ApiClient, image: str | None) -> str:
    """Complete, to paste into a terminal whose kubectl points at the cluster."""
    nodes = get_json(api, "/api/v1/nodes", [("limit", "1000")]).get("items") or []
    found = _Found(nodes, None, {}, None)
    gke = "gke" in _providers(nodes)
    text = manifest(image, len(nodes), found.managed, _version(api), gke)
    return f"kubectl apply -f - <<'EOF'\n{text}EOF"
