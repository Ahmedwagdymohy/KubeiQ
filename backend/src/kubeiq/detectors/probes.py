"""Readiness and liveness probe failures."""

from datetime import UTC, datetime, timedelta

from kubeiq.collectors.models import (
    ContainerSnapshot,
    EventRecord,
    EvidenceBundle,
    PodSnapshot,
    Probe,
)
from kubeiq.detectors import changes
from kubeiq.detectors.commands import target
from kubeiq.detectors.helpers import app_containers, events_for, workload_of
from kubeiq.detectors.models import Certainty, Finding, Severity
from kubeiq.detectors.registry import detector

RECENT_FAILURE = timedelta(minutes=2)
FLAPPING_FAILURES = 5


@detector("probes")
def detect_probe_failures(bundle: EvidenceBundle) -> list[Finding]:
    findings = []
    now = datetime.now(UTC)
    # Not limited to unhealthy pods: a pod can fail readiness for minutes before it is flagged.
    for pod in bundle.pods:
        events = [e for e in events_for(bundle, pod.ref) if e.reason == "Unhealthy"]
        for kind in ("Readiness", "Liveness"):
            failing = [e for e in events if e.message.startswith(f"{kind} probe failed")]
            if not failing:
                continue
            container = _probed_container(app_containers(pod), kind)
            if container and container.ready and _settled(failing, now):
                continue  # it failed while starting, or before a fix: it passes now
            probe = (
                (container.readiness_probe if kind == "Readiness" else container.liveness_probe)
                if container
                else None
            )
            finding = Finding(
                detector="probes",
                type=f"{kind}ProbeFailed",
                severity=Severity.WARNING if kind == "Readiness" else Severity.CRITICAL,
                resource=pod.ref,
                workload=workload_of(pod),
                summary=(
                    f"{kind} probe failing for pod {pod.name} "
                    f"({sum(e.count for e in failing)} times): {failing[0].message[:200]}"
                ),
                evidence=[e.ref for e in failing],
                commands=[f"kubectl describe pod {pod.name} -n {pod.namespace}"],
                details={"probe": probe.summary if probe else None},
            )
            if container and probe:
                _explain(finding, container, probe, failing[0].message, kind)
                fix = _port_patch(pod, container, probe, kind, failing[0].message)
                if fix:
                    command, finding.change = fix
                    finding.commands.insert(0, command)
            findings.append(finding)
    return findings


def _settled(failing: list[EventRecord], now: datetime) -> bool:
    """A ready container whose probe failures are few or old is fine. Many recent failures on
    a ready container mean it flaps, which is worth reporting."""
    last = max((e.last_seen for e in failing if e.last_seen), default=None)
    recent = last is not None and now - last < RECENT_FAILURE
    return not recent or sum(e.count for e in failing) < FLAPPING_FAILURES


def _probed_container(containers: list[ContainerSnapshot], kind: str) -> ContainerSnapshot | None:
    attr = "readiness_probe" if kind == "Readiness" else "liveness_probe"
    return next((c for c in containers if getattr(c, attr)), None)


def _explain(
    finding: Finding, container: ContainerSnapshot, probe: Probe, message: str, kind: str
) -> None:
    lower = message.lower()
    if isinstance(probe.port, int) and container.ports and probe.port not in container.ports:
        finding.cause = (
            f"{kind} probe uses port {probe.port}; container listens on "
            f"{', '.join(map(str, container.ports))}"
        )
        finding.fix = f"Point the {kind.lower()} probe at the port the app actually serves"
        finding.certainty = Certainty.HIGH
    elif "statuscode: 404" in lower or "404" in lower:
        finding.cause = f"{kind} probe path {probe.path} returns 404"
        finding.fix = "Use a health endpoint the app actually exposes"
        finding.certainty = Certainty.HIGH
    elif "connection refused" in lower:
        finding.cause = f"Nothing listens on probe port {probe.port}"
        finding.fix = (
            "Check the app's listen port or increase initialDelaySeconds if it starts slowly"
        )
        finding.certainty = Certainty.MEDIUM
    elif "timeout" in lower or "deadline exceeded" in lower:
        finding.cause = f"{kind} probe times out"
        finding.fix = "Raise timeoutSeconds or investigate why the health endpoint is slow"
        finding.certainty = Certainty.MEDIUM


def _port_patch(
    pod: PodSnapshot, container: ContainerSnapshot, probe: Probe, kind: str, message: str = ""
) -> tuple[str, changes.SetProbePort | None] | None:
    """Ready-to-run patch pointing the probe at the container's real port."""
    if not (
        isinstance(probe.port, int)
        and len(container.ports) == 1
        and probe.port not in container.ports
    ):
        return None
    workload = workload_of(pod)
    if workload.split("/")[0] not in {
        "Deployment",
        "StatefulSet",
        "DaemonSet",
    } or probe.kind not in {
        "http-get",
        "tcp",
    }:
        return None
    index = app_containers(pod).index(container)
    field = "httpGet" if probe.kind == "http-get" else "tcpSocket"
    path = f"/spec/template/spec/containers/{index}/{kind.lower()}Probe/{field}/port"
    command = (
        f"kubectl patch {target(workload)} -n {pod.namespace} --type json "
        f'-p \'[{{"op":"replace","path":"{path}","value":{container.ports[0]}}}]\''
    )
    found = changes.workload_target(workload)
    if found is None:
        return command, None
    change = changes.SetProbePort(
        target=found,
        container=container.name,
        probe="readiness" if kind == "Readiness" else "liveness",
        handler="httpGet" if probe.kind == "http-get" else "tcpSocket",
        was=probe.port,
        port=container.ports[0],
        refused="connection refused" in message.lower(),
    )
    return command, change
