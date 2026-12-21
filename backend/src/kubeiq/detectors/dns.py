"""Cluster DNS: when CoreDNS is down, every name lookup in the cluster fails."""

from kubeiq.collectors.models import EvidenceBundle
from kubeiq.detectors.models import Certainty, Finding, Severity
from kubeiq.detectors.registry import detector

_NAMES = {"coredns", "kube-dns", "rke2-coredns-rke2-coredns"}
_NAMESPACE = "kube-system"


@detector("cluster_dns")
def detect_cluster_dns(bundle: EvidenceBundle) -> list[Finding]:
    findings = []
    for w in bundle.workloads:
        if w.namespace != _NAMESPACE or w.name not in _NAMES or w.kind != "Deployment":
            continue
        if w.ready >= max(w.desired, 1):
            continue
        ns = f"-n {_NAMESPACE}"
        down = w.ready == 0
        finding = Finding(
            detector="cluster_dns",
            type="ClusterDNSDown" if down else "ClusterDNSDegraded",
            severity=Severity.CRITICAL if down else Severity.WARNING,
            resource=w.ref,
            workload=w.ref,
            summary=(
                f"Cluster DNS ({w.name}) has {w.ready} of {w.desired} pods ready"
                + (": names do not resolve in any namespace" if down else "")
            ),
            commands=[
                f"kubectl get pods {ns} -l k8s-app=kube-dns -o wide",
                f"kubectl logs deployment/{w.name} {ns} --tail=50",
            ],
            details={"desired": w.desired, "ready": w.ready},
        )
        if w.desired == 0:
            finding.cause = f"Cluster DNS is off: Deployment {w.name} is scaled to 0"
            finding.certainty = Certainty.HIGH
            finding.fix = "Scale CoreDNS back up"
            finding.commands.insert(0, f"kubectl scale deployment/{w.name} --replicas=2 {ns}")
        else:
            # Why the pods are not ready comes from the pod detectors, which share this incident.
            finding.symptom = True
        findings.append(finding)
    return findings
