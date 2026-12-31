"""Rules on metrics (ADR 0042): what state and events cannot show.

They run only when the cluster has a metrics source; ``bundle.metrics`` is empty otherwise, and
every other rule works as before. Each finding carries the query it came from.
"""

from kubeiq.collectors.models import ContainerSnapshot, EvidenceBundle, MetricFact, PodSnapshot
from kubeiq.detectors.commands import format_cpu, target, to_millicores
from kubeiq.detectors.helpers import workload_of
from kubeiq.detectors.models import Certainty, Finding, Severity
from kubeiq.detectors.registry import detector

THROTTLED = 0.25  # a quarter of the periods: latency suffers, and it is rarely noise
ERROR_RATE = 0.05
STEADY_MINUTES = 10.0
SUDDEN_MINUTES = 2.0


def _percent(share: float) -> str:
    return f"{round(share * 100)}%"


def _mebibytes(amount: float | str) -> str:
    return f"{round(float(amount) / 1024 / 1024)}Mi"


def _container(pod: PodSnapshot, name: str | None) -> ContainerSnapshot | None:
    return next((c for c in pod.containers if c.name == name), None)


@detector("cpu_throttling")
def detect_throttling(bundle: EvidenceBundle) -> list[Finding]:
    pods = {p.ref: p for p in bundle.pods}
    findings = []
    for fact in bundle.metrics:
        pod = pods.get(fact.ref)
        if fact.kind != "cpu_throttling" or pod is None or fact.value < THROTTLED:
            continue
        container = _container(pod, fact.container)
        limit = container.limits.get("cpu") if container else None
        if container is None or limit is None:
            continue  # throttling comes from a limit; without one this is another series
        workload = workload_of(pod)
        millicores = to_millicores(limit)
        raised = format_cpu(max(millicores * 2, 200)) if millicores else None
        commands = []
        if raised:
            commands.append(
                f"kubectl set resources {target(workload)} -c {container.name} "
                f"--limits=cpu={raised} -n {pod.namespace}"
            )
        findings.append(
            Finding(
                detector="cpu_throttling",
                type="CPUThrottled",
                severity=Severity.WARNING,
                resource=pod.ref,
                workload=workload,
                summary=(
                    f"Container '{container.name}' is held back by its CPU limit "
                    f"{_percent(fact.value)} of the time"
                ),
                cause=(
                    f"CPU limit {limit} is too low: container '{container.name}' is throttled "
                    f"{_percent(fact.value)} of the time"
                ),
                certainty=Certainty.HIGH,
                fix=(
                    f"Raise the CPU limit to {raised}, or remove it and keep the request. "
                    "Throttling shows as slow answers and failed probes, not as an error"
                    if raised
                    else "Raise the CPU limit, or remove it and keep the request"
                ),
                commands=commands,
                details={
                    "container": container.name,
                    "cpu_limit": limit,
                    "throttled": fact.value,
                    "metric": (
                        f"Throttled in {_percent(fact.value)} of its CPU periods over the last "
                        "10 minutes"
                    ),
                    "metric_query": fact.query,
                },
            )
        )
    return findings


@detector("error_rate")
def detect_error_rate(bundle: EvidenceBundle) -> list[Finding]:
    findings = []
    for fact in bundle.metrics:
        if fact.kind != "error_rate" or fact.value < ERROR_RATE:
            continue
        before = float(fact.details.get("before", -1.0))
        if before < 0 or fact.value < 3 * before + 0.01:
            continue  # it was failing like this before the rollout too, or nobody knows
        kind, namespace, name = fact.ref.split("/")
        findings.append(
            Finding(
                detector="error_rate",
                type="ErrorsAfterRollout",
                severity=Severity.CRITICAL,
                resource=fact.ref,
                workload=fact.ref,
                summary=f"{name} answers {_percent(fact.value)} of requests with a 5xx error",
                cause=(
                    f"5xx answers rose from {_percent(before)} to {_percent(fact.value)} after "
                    f"the rollout at {str(fact.details.get('rolled_out', ''))[11:16]} UTC"
                ),
                certainty=Certainty.MEDIUM,
                fix=(
                    "Roll back to the previous version, then find what the new one changed. "
                    "The pods are running: the errors come from inside the app"
                ),
                commands=[f"kubectl rollout undo {kind.lower()}/{name} -n {namespace}"],
                details={
                    "error_rate": fact.value,
                    "error_rate_before": before,
                    "metric": (
                        f"{_percent(fact.value)} of requests fail now; {_percent(before)} did "
                        "one minute before the rollout"
                    ),
                    "metric_query": fact.query,
                },
            )
        )
    return findings


def memory_story(fact: MetricFact, limit: str | None) -> str:
    low, high = _mebibytes(fact.details["from_bytes"]), _mebibytes(fact.details["to_bytes"])
    if fact.value >= STEADY_MINUTES:
        return (
            f"Memory grew steadily from {low} to {high} over {round(fact.value)} minutes before "
            "the kill: a leak or a cache without a bound. A higher limit only delays it"
        )
    if fact.value <= SUDDEN_MINUTES:
        return (
            f"Memory reached {high} within {max(round(fact.value), 1)} minute of starting: the "
            f"limit{f' {limit}' if limit else ''} is below what the app needs to start"
        )
    return f"Memory rose from {low} to {high} in {round(fact.value)} minutes before the kill"


def annotate(findings: list[Finding], bundle: EvidenceBundle) -> None:
    """Say how memory behaved before an OOM kill. The cause stays the rule's own, so the same
    problem keeps its signature in Team Memory; the metric is added as evidence and as advice."""
    trends = {(f.ref, f.container): f for f in bundle.metrics if f.kind == "memory_trend"}
    for finding in findings:
        if finding.type != "OOMKilled":
            continue
        fact = trends.get((finding.resource, finding.details.get("container")))
        if fact is None:
            continue
        story = memory_story(fact, finding.details.get("memory_limit"))
        finding.details["metric"] = story
        finding.details["metric_query"] = fact.query
        finding.details["memory_growth_minutes"] = fact.value
        if fact.value >= STEADY_MINUTES and finding.fix:
            finding.fix = (
                f"{finding.fix}. Memory climbed steadily before the kill, so look for a leak: "
                "raising the limit buys time, it does not fix it"
            )
