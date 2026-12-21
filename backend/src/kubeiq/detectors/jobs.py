"""Jobs: a Job whose pods fail."""

from datetime import timedelta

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

_CRON_RECENT = timedelta(minutes=10)
_CRON_EVENTS = {
    "FailedNeedsStart",
    "TooManyMissedTimes",
    "MissSchedule",
    "UnparseableSchedule",
    "InvalidSchedule",
    "FailedCreate",
}


def rerun_command(name: str, namespace: str, change: str = "") -> str:
    """``change`` is an extra jq step, e.g. ``.spec.activeDeadlineSeconds = 600``."""
    command = _RERUN.format(name=name, namespace=namespace)
    return command.replace("' | kubectl", f" | {change}' | kubectl") if change else command


@detector("job_deadline")
def detect_stopped_jobs(bundle: EvidenceBundle) -> list[Finding]:
    """Jobs the controller gave up on. Their pods may already be gone, so look at the Job."""
    findings = []
    for job in bundle.jobs:
        if not job.failed_reason:
            continue
        ns = f"-n {job.namespace}"
        finding = Finding(
            detector="job_deadline",
            type="JobFailed",
            severity=Severity.CRITICAL,
            resource=job.ref,
            workload=job.ref,
            summary=f"Job {job.name} failed: {job.failed_message or job.failed_reason}",
            evidence=[e.ref for e in events_for(bundle, job.ref)],
            commands=[f"kubectl describe job {job.name} {ns}"],
            details={"reason": job.failed_reason, "failed_pods": job.failed},
        )
        if job.failed_reason == "DeadlineExceeded":
            limit = f" ({job.deadline_seconds}s)" if job.deadline_seconds else ""
            finding.type = "JobDeadlineExceeded"
            finding.cause = (
                f"Job {job.name} ran longer than its activeDeadlineSeconds{limit} and was stopped"
            )
            finding.certainty = Certainty.HIGH
            finding.fix = (
                "Run it again with a deadline that fits how long the work takes, "
                "or find out why it got slower"
            )
            finding.commands.insert(
                0,
                rerun_command(
                    job.name, job.namespace, ".spec.activeDeadlineSeconds = <deadline-seconds>"
                ),
            )
        else:
            # BackoffLimitExceeded: why the pods fail comes from the pod finding beside this one.
            finding.symptom = True
            tries = f" after {job.failed} failed pod(s)" if job.failed else ""
            finding.summary = f"Job {job.name} gave up{tries} (backoffLimit {job.backoff_limit})"
        findings.append(finding)
    return findings


@detector("cronjob")
def detect_cronjobs(bundle: EvidenceBundle) -> list[Finding]:
    findings = []
    for cron in bundle.cronjobs:
        # The controller repeats these every few seconds while they hold; an old one is over.
        events = [
            e
            for e in events_for(bundle, cron.ref)
            if e.reason in _CRON_EVENTS
            and not (e.last_seen and bundle.collected_at - e.last_seen > _CRON_RECENT)
        ]
        if not events or cron.suspended:
            continue
        event = events[0]
        ns = f"-n {cron.namespace}"
        finding = Finding(
            detector="cronjob",
            type="CronJobNotRunning",
            severity=Severity.WARNING,
            resource=cron.ref,
            workload=cron.ref,
            summary=f"CronJob {cron.name} is not starting its Jobs ({cron.schedule})",
            cause=applog.quote(event.message),
            certainty=Certainty.MEDIUM,
            evidence=[e.ref for e in events],
            commands=[f"kubectl describe cronjob {cron.name} {ns}"],
            verify=[f"kubectl get cronjob {cron.name} {ns}"],
            details={"schedule": cron.schedule, "reason": event.reason},
        )
        text = event.message.lower()
        if "too many missed start time" in text or event.reason == "TooManyMissedTimes":
            finding.cause = (
                f"CronJob {cron.name} missed more than 100 runs in a row and stopped scheduling"
            )
            finding.certainty = Certainty.HIGH
            finding.fix = (
                "Set startingDeadlineSeconds so only recent misses count; the next run then starts"
            )
            finding.commands.insert(
                0,
                f"kubectl patch cronjob {cron.name} {ns} --type merge "
                '-p \'{"spec":{"startingDeadlineSeconds":300}}\'',
            )
        elif event.reason in {"UnparseableSchedule", "InvalidSchedule"}:
            finding.cause = (
                f"CronJob {cron.name} has a schedule Kubernetes cannot read: {cron.schedule}"
            )
            finding.certainty = Certainty.HIGH
            finding.fix = "Correct the schedule (five fields: minute hour day month weekday)"
            finding.commands.insert(
                0,
                f"kubectl patch cronjob {cron.name} {ns} --type merge "
                '-p \'{"spec":{"schedule":"<schedule>"}}\'',
            )
        findings.append(finding)
    return findings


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
