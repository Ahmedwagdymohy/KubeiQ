"""Jobs: a Job whose pods fail."""

from datetime import timedelta

from kubeiq.collectors.models import EvidenceBundle, JobSnapshot
from kubeiq.detectors import applog
from kubeiq.detectors.helpers import events_for, logs_for, workload_of
from kubeiq.detectors.models import Certainty, Finding, Severity
from kubeiq.detectors.patterns import match_logs
from kubeiq.detectors.registry import detector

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
    """Re-create a finished Job from its own spec, without the fields the API server filled in:
    it refuses them on a new object. The selector is made from the Job's uid, so it goes too,
    except with ``manualSelector``, where it is the author's and the new Job needs it.

    ``change`` is an extra jq step, e.g. ``.spec.activeDeadlineSeconds = 600``."""
    step = f" | {change}" if change else ""
    return (
        f"kubectl get job {name} -n {namespace} -o json | jq 'del(.status, .metadata.uid, "
        ".metadata.resourceVersion, .metadata.creationTimestamp, .metadata.managedFields, "
        "(.metadata, .spec.template.metadata "
        '| .labels["controller-uid", "batch.kubernetes.io/controller-uid"])) '
        f"| if .spec.manualSelector then . else del(.spec.selector) end{step}' "
        "| kubectl replace --force -f -"
    )


def rerun_from_cronjob(name: str, namespace: str, cronjob: str) -> str:
    """Run a CronJob's failed Job again from the CronJob as it is now, so a fix made there is
    in it. The new Job is written out before the failed one of that name is replaced: when the
    CronJob is gone, nothing is lost."""
    return (
        f"kubectl create job {name} --from=cronjob/{cronjob} -n {namespace} "
        "--dry-run=client -o json | kubectl replace --force -f -"
    )


def _cronjob_of(job: JobSnapshot | None) -> str | None:
    owner = (job.owner if job else None) or ""
    return owner.removeprefix("CronJob/") if owner.startswith("CronJob/") else None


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
            if cronjob := _cronjob_of(job):
                finding.commands[:0] = [
                    f"kubectl patch cronjob {cronjob} {ns} --type merge -p "
                    '\'{"spec":{"jobTemplate":{"spec":{"activeDeadlineSeconds":'
                    "<deadline-seconds>}}}}'",
                    rerun_from_cronjob(job.name, job.namespace, cronjob),
                ]
            else:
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
            _quote_gone_pod(finding, bundle, job)
        findings.append(finding)
    return findings


def _quote_gone_pod(finding: Finding, bundle: EvidenceBundle, job: JobSnapshot) -> None:
    """The Job's pods are gone, but a log store kept what the last one wrote: quote the line it
    failed on. Then this finding is the cause, not a symptom of a pod finding beside it."""
    prefix = f"Pod/{job.namespace}/{job.name}-"
    here = {pod.ref for pod in bundle.pods}
    for excerpt in bundle.logs:
        if not excerpt.origin or not excerpt.pod.startswith(prefix) or excerpt.pod in here:
            continue
        found = applog.error_line(excerpt.lines)
        if not found:
            continue
        number, line = found
        finding.symptom = False
        finding.cause = applog.quote(line)
        finding.certainty = Certainty.MEDIUM
        finding.details["log_line"] = line
        finding.evidence.append(f"{excerpt.ref}@previous#L{number + 1}")
        finding.fix = "Fix what the log line names, then run the Job again"
        cronjob = _cronjob_of(job)
        finding.commands.insert(
            0,
            rerun_from_cronjob(job.name, job.namespace, cronjob)
            if cronjob
            else rerun_command(job.name, job.namespace),
        )
        return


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
        cronjob = _cronjob_of(next((j for j in bundle.jobs if j.ref == workload), None))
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
            rerun = rerun_command(job, pod.namespace)
            if cronjob:
                finding.fix += f". A change to the Job itself belongs in CronJob {cronjob}"
                rerun = rerun_from_cronjob(job, pod.namespace, cronjob)
            finding.commands.insert(0, rerun)
            break
        findings.append(finding)
    return findings
