"""Pods the kubelet evicted because their node ran out of memory or disk."""

import re

from kubeiq.collectors.models import EvidenceBundle
from kubeiq.detectors.commands import format_memory, target, to_mebibytes
from kubeiq.detectors.helpers import workload_of
from kubeiq.detectors.models import Certainty, Finding, Severity
from kubeiq.detectors.registry import detector

_RESOURCE = re.compile(r"low on resource: ([\w-]+)")
_USAGE = re.compile(
    r"Container (\S+) was using (\w+), (?:which exceeds its )?request (?:is|of) (\w+)"
)
_SETTABLE = {"Deployment", "StatefulSet", "DaemonSet"}


@detector("eviction")
def detect_evictions(bundle: EvidenceBundle) -> list[Finding]:
    findings = []
    for pod in bundle.pods:
        if pod.phase != "Failed" or pod.reason != "Evicted":
            continue
        message = pod.message or ""
        resource = (m.group(1) if (m := _RESOURCE.search(message)) else None) or "resources"
        workload = workload_of(pod)
        ns = f"-n {pod.namespace}"
        node = f"Node {pod.node}" if pod.node else "The node"
        finding = Finding(
            detector="eviction",
            type="Evicted",
            severity=Severity.WARNING,
            resource=pod.ref,
            workload=workload,
            summary=f"Pod {pod.name} was evicted: its node ran low on {resource}",
            cause=f"{node} ran low on {resource} and evicted the pod",
            certainty=Certainty.HIGH,
            fix="Give the pods a request that matches what they use, so they land on nodes "
            "with room",
            commands=[f"kubectl describe node {pod.node}"] if pod.node else [],
            details={"node": pod.node, "resource": resource, "message": message[:300]},
        )
        usage = _USAGE.search(message)
        snapshot = next((w for w in bundle.workloads if w.ref == workload), None)
        if usage and resource == "memory":
            container, used, request = usage.groups()
            finding.cause = (
                f"{node} ran low on memory and evicted the pod: container '{container}' used "
                f"{used} with a request of {request}"
            )
            size = to_mebibytes(used)
            if size and workload.split("/")[0] in _SETTABLE:
                rounded = format_memory(max(64, -(-int(size) // 64) * 64))
                finding.commands.insert(
                    0,
                    f"kubectl set resources {target(workload)} -c {container} "
                    f"--requests=memory={rounded} {ns}",
                )
        if snapshot and snapshot.selector:
            selector = ",".join(f"{k}={v}" for k, v in sorted(snapshot.selector.items()))
            finding.commands.append(
                f"kubectl delete pods {ns} -l {selector} --field-selector=status.phase=Failed"
            )
        findings.append(finding)
    return findings
