"""Services that route to nothing: selector typos or no ready pods."""

from difflib import SequenceMatcher

from kubeiq.collectors.models import (
    EvidenceBundle,
    PodSnapshot,
    ServiceSnapshot,
    WorkloadSnapshot,
)
from kubeiq.detectors.changes import SetSelector, Target
from kubeiq.detectors.helpers import workload_of
from kubeiq.detectors.models import Certainty, Finding, Severity
from kubeiq.detectors.registry import detector

SIMILARITY = 0.75


def _matches(selector: dict[str, str], labels: dict[str, str]) -> bool:
    return all(labels.get(k) == v for k, v in selector.items())


@detector("service_endpoints")
def detect_service_without_endpoints(bundle: EvidenceBundle) -> list[Finding]:
    findings = []
    for svc in bundle.services:
        if not svc.selector or svc.ready_endpoints > 0:
            continue
        pods = [p for p in bundle.pods if p.namespace == svc.namespace]
        matching = [p for p in pods if _matches(svc.selector, p.labels)]
        if matching:
            findings.append(_no_ready_pods(svc, matching))
        elif stopped := _at_zero(svc, bundle.workloads):
            # The selector is right: what it selects runs no pods. While KubeiQ holds it asleep
            # that is what someone asked for.
            if not all(w.asleep for w in stopped):
                findings.append(_scaled_to_zero(svc, [w for w in stopped if not w.asleep]))
        else:
            findings.append(_selector_mismatch(svc, pods))
    return findings


def _no_ready_pods(svc: ServiceSnapshot, matching: list[PodSnapshot]) -> Finding:
    workload = workload_of(matching[0])
    return Finding(
        detector="service_endpoints",
        type="NoReadyEndpoints",
        severity=Severity.CRITICAL,
        resource=svc.ref,
        workload=workload,
        summary=(
            f"Service {svc.name} has no ready endpoints: "
            f"{len(matching)} matching pod(s), none ready"
        ),
        symptom=True,
        details={"selector": svc.selector, "pods": [p.ref for p in matching]},
    )


def _at_zero(svc: ServiceSnapshot, workloads: list[WorkloadSnapshot]) -> list[WorkloadSnapshot]:
    return [
        w
        for w in workloads
        if w.namespace == svc.namespace
        and w.kind != "DaemonSet"
        and w.desired == 0
        and _matches(svc.selector, w.pod_labels or w.selector)
    ]


def _scaled_to_zero(svc: ServiceSnapshot, stopped: list[WorkloadSnapshot]) -> Finding:
    names = ", ".join(f"{w.kind} {w.name}" for w in stopped[:3])
    first = f"{stopped[0].kind.lower()}/{stopped[0].name}"
    verb = "is" if len(stopped) == 1 else "are"
    return Finding(
        detector="service_endpoints",
        type="ScaledToZero",
        severity=Severity.WARNING,
        resource=svc.ref,
        workload=svc.ref,
        summary=f"Service {svc.name} has no pods: {names} {verb} scaled to zero",
        cause=f"{names} {verb} scaled to zero, so Service {svc.name} has no pods",
        certainty=Certainty.HIGH,
        fix=f"Scale {stopped[0].kind} {stopped[0].name} up if it should be running",
        commands=[f"kubectl scale {first} --replicas=1 -n {svc.namespace}"],
        verify=[f"kubectl rollout status {first} -n {svc.namespace} --timeout=120s"],
        details={"selector": svc.selector, "scaled_to_zero": [w.ref for w in stopped]},
    )


def _selector_mismatch(svc: ServiceSnapshot, pods: list[PodSnapshot]) -> Finding:
    selector = ", ".join(f"{k}={v}" for k, v in svc.selector.items())
    finding = Finding(
        detector="service_endpoints",
        type="SelectorMismatch",
        severity=Severity.CRITICAL,
        resource=svc.ref,
        workload=svc.ref,
        summary=f"Service {svc.name} selects no pods (selector {selector})",
        cause=f"Service selector {selector} matches no pods",
        certainty=Certainty.MEDIUM,
        fix="Update the Service selector to match the pod labels, or fix the pod labels",
        commands=[
            f"kubectl get pods -n {svc.namespace} --show-labels",
            f"kubectl edit service {svc.name} -n {svc.namespace}",
        ],
        verify=[
            f"kubectl get endpointslices -n {svc.namespace} "
            f"-l kubernetes.io/service-name={svc.name}"
        ],
        details={"selector": svc.selector},
    )
    near = _closest_labels(svc.selector, pods)
    if near:
        key, wanted, actual, pod = near
        finding.cause = f"Service selector {key}={wanted} matches no pods (pods use {key}={actual})"
        finding.fix = f"Change the Service selector to {key}={actual}"
        finding.certainty = Certainty.HIGH
        finding.workload = workload_of(pod)
        finding.commands = [
            f"kubectl patch service {svc.name} -n {svc.namespace} "
            f'-p \'{{"spec":{{"selector":{{"{key}":"{actual}"}}}}}}\''
        ]
        finding.change = SetSelector(
            target=Target(kind="Service", namespace=svc.namespace, name=svc.name),
            key=key,
            was=wanted,
            value=actual,
        )
        finding.details["suggested_selector"] = {key: actual}
    return finding


def _closest_labels(
    selector: dict[str, str], pods: list[PodSnapshot]
) -> tuple[str, str, str, PodSnapshot] | None:
    best: tuple[float, str, str, str, PodSnapshot] | None = None
    for pod in pods:
        for key, wanted in selector.items():
            actual = pod.labels.get(key)
            if actual is None or actual == wanted:
                continue
            others = {k: v for k, v in selector.items() if k != key}
            if not _matches(others, pod.labels):
                continue
            score = SequenceMatcher(None, wanted, actual).ratio()
            if score >= SIMILARITY and (best is None or score > best[0]):
                best = (score, key, wanted, actual, pod)
    return best[1:] if best else None
