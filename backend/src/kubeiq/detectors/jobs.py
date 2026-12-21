"""Jobs: a Job whose pods fail."""

from kubeiq.collectors.models import EvidenceBundle
from kubeiq.detectors import applog
from kubeiq.detectors.helpers import events_for, logs_for, workload_of
from kubeiq.detectors.models import Certainty, Finding, Severity
from kubeiq.detectors.patterns import match_logs
from kubeiq.detectors.registry import detector

# Re-create a finished Job from its own spec. The fields removed are the ones the API server
# filled in, which it refuses on a new object.
_RERUN = (
    "kubectl get job {name} -n {namespace} -o json | jq 'del(.status, .metadata.uid, "
    ".metadata.resourceVersion, .metadata.creationTimestamp, .metadata.managedFields, "
    ".metadata.ownerReferences, .spec.selector, "
    '.spec.template.metadata.labels["controller-uid"], '
    '.spec.template.metadata.labels["batch.kubernetes.io/controller-uid"])\' '
    "| kubectl replace --force -f -"
)


def rerun_command(name: str, namespace: str) -> str:
    return _RERUN.format(name=name, namespace=namespace)


@detector("job_failed")
def detect_failed_jobs(bundle: EvidenceBundle) -> list[Finding]:
    findings = []
    for pod in bundle.unhealthy_pods:
        workload = workload_of(pod)
        if not workload.startswith("Job/") or pod.phase != "Failed":
            continue
        failed = next(
            (c for c in pod.containers if c.state == "terminated" and (c.exit_code or 0) != 0),
            None,
        )
        if failed is None or failed.reason == "OOMKilled":
            continue
        job = workload.split("/")[-1]
        finding = Finding(
            detector="job_failed",
            type="JobFailed",
            severity=Severity.CRITICAL,
            resource=pod.ref,
            workload=workload,
            summary=f"Job {job} failed: container '{failed.name}' exited with code "
            f"{failed.exit_code}",
            evidence=[e.ref for e in events_for(bundle, pod.ref)],
            commands=[f"kubectl logs job/{job} -c {failed.name} -n {pod.namespace}"],
            details={"container": failed.name, "exit_code": failed.exit_code},
        )
        for excerpt in logs_for(bundle, pod, failed.name):
            matches = match_logs(excerpt.lines)
            found = (matches[0].line_number, matches[0].line, matches[0].cause) if matches else None
            if found is None and (line := applog.error_line(excerpt.lines)):
                found = (line[0], line[1], applog.quote(line[1]))
            if found is None:
                continue
            number, text, cause = found
            finding.cause = cause
            finding.certainty = Certainty.MEDIUM
            finding.details["log_line"] = text
            finding.evidence.append(f"{excerpt.ref}#L{number + 1}")
            finding.fix = "The Job stops with this error. Fix what it names, then run the Job again"
            finding.commands.insert(0, rerun_command(job, pod.namespace))
            break
        findings.append(finding)
    return findings
