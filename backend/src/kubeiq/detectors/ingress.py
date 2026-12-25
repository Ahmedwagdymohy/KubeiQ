"""Ingresses that route to a Service that is not there, and certificates about to expire."""

from datetime import timedelta
from difflib import get_close_matches

from kubeiq.collectors.models import EvidenceBundle
from kubeiq.detectors.changes import SetIngressBackend, Target
from kubeiq.detectors.models import Certainty, Finding, Severity
from kubeiq.detectors.registry import detector

EXPIRES_SOON = timedelta(days=14)


@detector("ingress_backend")
def detect_missing_backends(bundle: EvidenceBundle) -> list[Finding]:
    findings = []
    for ing in bundle.ingresses:
        services = [s.name for s in bundle.services if s.namespace == ing.namespace]
        missing = [b for b in ing.backends if b.service not in services]
        if not missing:
            continue
        backend = missing[0]
        ns = f"-n {ing.namespace}"
        route = f"{backend.host or '*'}{backend.path or '/'}"
        finding = Finding(
            detector="ingress_backend",
            type="IngressBackendMissing",
            severity=Severity.CRITICAL,
            resource=ing.ref,
            workload=ing.ref,
            summary=f"Ingress {ing.name} sends {route} to a Service that does not exist",
            cause=f"Ingress {ing.name} routes to Service {backend.service}, which does not exist",
            certainty=Certainty.HIGH,
            fix=f"Create Service {backend.service}, or point the Ingress at the right Service",
            commands=[f"kubectl get services {ns}", f"kubectl describe ingress {ing.name} {ns}"],
            verify=[f"kubectl describe ingress {ing.name} {ns}"],
            details={"missing": [b.service for b in missing], "route": route},
        )
        near = get_close_matches(backend.service, services, n=1, cutoff=0.6)
        if near:
            finding.cause = f"{finding.cause} (the namespace has Service {near[0]})"
            finding.fix = f"Point the Ingress at Service {near[0]}"
            finding.commands.insert(
                0,
                f"kubectl patch ingress {ing.name} {ns} --type json -p "
                f'\'[{{"op":"replace","path":"{backend.pointer}","value":"{near[0]}"}}]\'',
            )
            finding.change = SetIngressBackend(
                target=Target(kind="Ingress", namespace=ing.namespace, name=ing.name),
                pointer=backend.pointer,
                was=backend.service,
                value=near[0],
            )
        else:
            finding.commands.insert(0, f"kubectl edit ingress {ing.name} {ns}")
        findings.append(finding)
    return findings


@detector("certificate")
def detect_certificates(bundle: EvidenceBundle) -> list[Finding]:
    findings = []
    for cert in bundle.certificates:
        left = cert.not_after - bundle.collected_at if cert.not_after else None
        if cert.ready and (left is None or left > EXPIRES_SOON):
            continue
        ns = f"-n {cert.namespace}"
        names = ", ".join(cert.dns_names[:3]) or cert.name
        finding = Finding(
            detector="certificate",
            type="CertificateExpiring",
            severity=Severity.WARNING,
            resource=cert.ref,
            workload=cert.ref,
            summary=f"Certificate {cert.name} ({names}) needs attention",
            certainty=Certainty.HIGH,
            commands=[
                f"kubectl describe certificate {cert.name} {ns}",
                f"kubectl get certificaterequests {ns}",
            ],
            details={"dns_names": cert.dns_names},
        )
        if left is not None and left <= timedelta(0):
            finding.type, finding.severity = "CertificateExpired", Severity.CRITICAL
            finding.cause = f"The certificate for {names} expired on {cert.not_after:%d %b %Y}"
        elif left is not None and left <= EXPIRES_SOON:
            finding.cause = (
                f"The certificate for {names} expires in {max(left.days, 0)} day(s) "
                f"({cert.not_after:%d %b %Y}) and has not been renewed"
            )
        else:
            finding.type = "CertificateNotReady"
            finding.cause = (
                f"The certificate for {names} is not issued: {cert.message or 'not ready'}"
            )
        if not cert.ready and cert.message and left is not None:
            finding.cause = f"{finding.cause}. Renewal fails: {cert.message[:160]}"
        finding.fix = "Fix what the issuer reports; cert-manager then renews it on its own"
        findings.append(finding)
    return findings
