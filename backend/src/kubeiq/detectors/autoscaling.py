"""Autoscalers that cannot scale: no target, no metrics, or already at their maximum."""

import math
from difflib import get_close_matches

from kubeiq.collectors.models import AutoscalerSnapshot, Condition, EvidenceBundle
from kubeiq.detectors.changes import SetResource, SetScaleTarget, Target, workload_target
from kubeiq.detectors.commands import target
from kubeiq.detectors.models import Certainty, Finding, Severity
from kubeiq.detectors.registry import detector

METRICS_SERVER = (
    "kubectl apply -f "
    "https://github.com/kubernetes-sigs/metrics-server/releases/latest/download/components.yaml"
)
_SETTABLE = {"Deployment", "StatefulSet"}


def _condition(hpa: AutoscalerSnapshot, kind: str, status: str) -> Condition | None:
    return next((c for c in hpa.conditions if c.type == kind and c.status == status), None)


@detector("autoscaler")
def detect_autoscalers(bundle: EvidenceBundle) -> list[Finding]:
    findings = []
    for hpa in bundle.autoscalers:
        finding = _target_missing(bundle, hpa) or _no_metrics(bundle, hpa) or _at_max(hpa)
        if finding:
            findings.append(finding)
    return findings


def _base(hpa: AutoscalerSnapshot, kind: str, summary: str, workload: str) -> Finding:
    return Finding(
        detector="autoscaler",
        type=kind,
        severity=Severity.WARNING,
        resource=hpa.ref,
        workload=workload,
        summary=summary,
        commands=[f"kubectl describe hpa {hpa.name} -n {hpa.namespace}"],
        verify=[f"kubectl get hpa {hpa.name} -n {hpa.namespace}"],
        details={"target": hpa.target, "min": hpa.min_replicas, "max": hpa.max_replicas},
    )


def _target_missing(bundle: EvidenceBundle, hpa: AutoscalerSnapshot) -> Finding | None:
    failed = _condition(hpa, "AbleToScale", "False")
    if not failed or failed.reason != "FailedGetScale":
        return None
    kind, _, rest = hpa.target.partition("/")
    name = rest.split("/")[-1]
    if any(w.ref == hpa.target for w in bundle.workloads):
        return None  # the target exists; the controller will catch up
    finding = _base(
        hpa,
        "ScaleTargetMissing",
        f"HorizontalPodAutoscaler {hpa.name} scales nothing: its target does not exist",
        hpa.ref,
    )
    finding.cause = (
        f"HorizontalPodAutoscaler {hpa.name} targets {kind} {name}, which does not exist"
    )
    finding.certainty = Certainty.HIGH
    names = [w.name for w in bundle.workloads if w.kind == kind and w.namespace == hpa.namespace]
    near = get_close_matches(name, names, n=1, cutoff=0.7)
    if near:
        finding.cause += f" (the namespace has {kind} {near[0]})"
        finding.fix = f"Point the autoscaler at {kind} {near[0]}"
        finding.commands.insert(
            0,
            f"kubectl patch hpa {hpa.name} -n {hpa.namespace} --type merge "
            f'-p \'{{"spec":{{"scaleTargetRef":{{"name":"{near[0]}"}}}}}}\'',
        )
        finding.change = SetScaleTarget(
            target=Target(kind="HorizontalPodAutoscaler", namespace=hpa.namespace, name=hpa.name),
            was=name,
            value=near[0],
        )
    else:
        finding.fix = f"Deploy {kind} {name}, or point the autoscaler at the right workload"
    return finding


def _no_metrics(bundle: EvidenceBundle, hpa: AutoscalerSnapshot) -> Finding | None:
    failed = _condition(hpa, "ScalingActive", "False")
    if not failed or not (failed.reason or "").startswith("FailedGet"):
        return None
    message = failed.message or ""
    finding = _base(
        hpa,
        "AutoscalerNoMetrics",
        f"HorizontalPodAutoscaler {hpa.name} cannot scale: it gets no metrics",
        hpa.target,
    )
    finding.details["message"] = message[:300]
    kind = hpa.target.split("/")[0]
    if "missing request for" in message:
        resource = message.split("missing request for", 1)[1].split()[0].strip(".,:")
        finding.cause = (
            f"The pods set no {resource} request, so the autoscaler cannot work out "
            "a usage percentage"
        )
        finding.certainty = Certainty.HIGH
        finding.fix = f"Set a {resource} request on every container of the workload"
        if kind in _SETTABLE:
            value = "100m" if resource == "cpu" else "128Mi"
            finding.commands.insert(
                0,
                f"kubectl set resources {target(hpa.target)} "
                f"--requests={resource}={value} -n {hpa.namespace}",
            )
            workload = workload_target(hpa.target)
            if workload and resource in ("cpu", "memory"):
                finding.change = SetResource(
                    target=workload,
                    section="requests",
                    resource="cpu" if resource == "cpu" else "memory",
                    value=value,
                )
    elif failed.reason == "FailedGetResourceMetric":
        finding.cause = (
            "The cluster's resource metrics are not available: metrics-server is missing "
            "or not ready"
        )
        finding.certainty = Certainty.MEDIUM
        finding.fix = "Install metrics-server, or repair it if it is installed"
        finding.commands[0:0] = [METRICS_SERVER, "kubectl get apiservice v1beta1.metrics.k8s.io"]
    else:
        finding.cause = f"The metric the autoscaler asks for is not served: {message[:160]}"
        finding.certainty = Certainty.MEDIUM
        finding.fix = "Check the metrics adapter that serves this metric"
    return finding


def _at_max(hpa: AutoscalerSnapshot) -> Finding | None:
    limited = _condition(hpa, "ScalingLimited", "True")
    if not limited or limited.reason != "TooManyReplicas" or hpa.current < hpa.max_replicas:
        return None
    finding = _base(
        hpa,
        "AutoscalerAtMax",
        f"HorizontalPodAutoscaler {hpa.name} is at its maximum of {hpa.max_replicas} replicas",
        hpa.target,
    )
    raised = hpa.max_replicas + max(1, math.ceil(hpa.max_replicas / 2))
    finding.cause = (
        f"Load asks for more than {hpa.max_replicas} replicas and the autoscaler may not add any"
    )
    finding.certainty = Certainty.HIGH
    finding.fix = f"Raise maxReplicas (to {raised}, if the nodes have room), or give each pod more"
    finding.commands.insert(
        0,
        f"kubectl patch hpa {hpa.name} -n {hpa.namespace} --type merge "
        f'-p \'{{"spec":{{"maxReplicas":{raised}}}}}\'',
    )
    return finding
