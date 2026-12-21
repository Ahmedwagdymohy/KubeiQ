"""Pods that are never created: the API server refuses them (quota, LimitRange, a missing
service account, an admission webhook, Pod Security).

Nothing shows on a pod because there is no pod. The reason is in the ``FailedCreate`` events
of the controller that keeps trying.
"""

import re
from collections.abc import Callable
from datetime import timedelta

from kubeiq.collectors.models import EventRecord, EvidenceBundle
from kubeiq.detectors.commands import (
    format_cpu,
    format_memory,
    target,
    to_mebibytes,
    to_millicores,
)
from kubeiq.detectors.models import Certainty, Finding, Severity
from kubeiq.detectors.registry import detector

STALE = timedelta(minutes=20)
_CONTROLLERS = {"ReplicaSet", "StatefulSet", "DaemonSet", "Job", "ReplicationController"}
_SETTABLE = {"Deployment", "StatefulSet", "DaemonSet"}

_QUOTA = re.compile(
    r"exceeded quota: (?P<quota>[\w.-]+), requested: (?P<requested>\S+), "
    r"used: (?P<used>\S+), limited: (?P<limited>\S+)"
)
_QUOTA_MUST = re.compile(r"failed quota: (?P<quota>[\w.-]+): must specify (?P<fields>[\w.,/-]+)")
_LIMIT_MAX = re.compile(
    r"maximum (?P<resource>cpu|memory) usage per (?P<per>Container|Pod) is (?P<max>\w+), "
    r"but (?P<what>limit|request) is (?P<asked>\w+)"
)
_LIMIT_MIN = re.compile(
    r"minimum (?P<resource>cpu|memory) usage per (?P<per>Container|Pod) is (?P<min>\w+), "
    r"but (?P<what>limit|request) is (?P<asked>\w+)"
)
_SERVICE_ACCOUNT = re.compile(
    r"error looking up service account (?P<namespace>[\w.-]+)/(?P<name>[\w.-]+): "
    r"serviceaccount \S+ not found"
)
_WEBHOOK_CALL = re.compile(r'failed calling webhook "(?P<webhook>[^"]+)": (?P<why>.*)', re.DOTALL)
_WEBHOOK_DENY = re.compile(
    r'admission webhook "(?P<webhook>[^"]+)" denied the request: (?P<why>.*)', re.DOTALL
)
_POD_SECURITY = re.compile(r'violates PodSecurity "(?P<level>\w+):[^"]*": (?P<why>.*)', re.DOTALL)
_CREATING = re.compile(r"^Error creating: ")


def owner_workload(bundle: EvidenceBundle, involved: str) -> str:
    """``ReplicaSet/shop/payment-6858dfbd56`` -> ``Deployment/shop/payment`` when it is known."""
    kind, _, rest = involved.partition("/")
    namespace, _, name = rest.rpartition("/")
    if kind != "ReplicaSet":
        return involved
    owners = [
        w
        for w in bundle.workloads
        if w.kind == "Deployment" and w.namespace == namespace and name.startswith(f"{w.name}-")
    ]
    if not owners:
        return involved
    return max(owners, key=lambda w: len(w.name)).ref


def _settled(bundle: EvidenceBundle, workload: str, event: EventRecord) -> bool:
    """The refusal is history: events stay for an hour, long after a fix let the pods in."""
    snapshot = next((w for w in bundle.workloads if w.ref == workload), None)
    if snapshot is not None:
        return snapshot.desired > 0 and min(snapshot.ready, snapshot.updated) >= snapshot.desired
    job = next((j for j in bundle.jobs if j.ref == workload), None)
    if job is not None:
        return job.complete or job.active > 0
    # An owner KubeiQ cannot see: go by how fresh the refusal is. Retries slow down to one
    # every quarter of an hour or so, so anything older than that has stopped.
    return bool(event.last_seen and bundle.collected_at - event.last_seen > STALE)


@detector("admission")
def detect_refused_pods(bundle: EvidenceBundle) -> list[Finding]:
    findings = []
    for event in bundle.events:
        if event.reason != "FailedCreate" or event.involved.split("/", 1)[0] not in _CONTROLLERS:
            continue
        workload = owner_workload(bundle, event.involved)
        if _settled(bundle, workload, event):
            continue
        finding = Finding(
            detector="admission",
            type="PodCreateFailed",
            severity=Severity.CRITICAL,
            resource=event.involved,
            workload=workload,
            summary=f"{workload.split('/')[0]} {workload.split('/')[-1]} cannot create its pods",
            evidence=[event.ref],
            commands=[_events_command(event)],
            details={"message": event.message[:500]},
        )
        for explain in _EXPLAINERS:
            if explain(finding, bundle, event):
                break
        else:
            finding.cause = _short(_CREATING.sub("", event.message))
            finding.certainty = Certainty.MEDIUM
        findings.append(finding)
    return findings


def _events_command(event: EventRecord) -> str:
    kind, _, rest = event.involved.partition("/")
    namespace, _, name = rest.rpartition("/")
    return (
        f"kubectl get events -n {namespace} "
        f"--field-selector involvedObject.kind={kind},involvedObject.name={name}"
    )


def _short(text: str, limit: int = 220) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else f"{text[: limit - 1].rstrip()}…"


def _namespace(finding: Finding) -> str:
    return finding.resource.split("/")[1]


def _retry_now(finding: Finding, event: EventRecord, after: int = 1) -> None:
    """The controller retries on its own, but after many refusals it waits minutes between
    tries. Any change to the controller makes it try at once; a note on it changes nothing else
    (a restart would need room for one more pod, which a quota may not have)."""
    kind, _, rest = event.involved.partition("/")
    namespace, _, name = rest.rpartition("/")
    finding.commands.insert(
        after,
        f'kubectl annotate {kind.lower()} {name} kubeiq.io/retried-at="$(date +%s)" '
        f"--overwrite -n {namespace}",
    )


def _pairs(text: str) -> dict[str, str]:
    return dict(part.split("=", 1) for part in text.rstrip(",").split(",") if "=" in part)


def _missing_pods(bundle: EvidenceBundle, workload: str) -> int:
    """How many pods the workload still has to create (at least one: it just failed)."""
    snapshot = next((w for w in bundle.workloads if w.ref == workload), None)
    if snapshot is None:
        return 1
    existing = sum(
        1
        for p in bundle.pods
        if p.namespace == snapshot.namespace
        and snapshot.selector
        and all(p.labels.get(k) == v for k, v in snapshot.selector.items())
    )
    return max(1, snapshot.desired - existing)


def _raised(resource: str, used: str, requested: str, times: int) -> str | None:
    """The quota value that lets ``times`` more pods in."""
    name = resource.removeprefix("requests.").removeprefix("limits.")
    if name == "cpu":
        have, need = to_millicores(used), to_millicores(requested)
        return None if have is None or need is None else format_cpu(have + need * times)
    if name in {"memory", "ephemeral-storage", "storage"}:
        size, more = to_mebibytes(used), to_mebibytes(requested)
        return None if size is None or more is None else format_memory(size + more * times)
    if used.isdigit() and requested.isdigit():
        return str(int(used) + int(requested) * times)
    return None


def _quota(finding: Finding, bundle: EvidenceBundle, event: EventRecord) -> bool:
    found = _QUOTA.search(event.message)
    if not found:
        return False
    quota, ns = found["quota"], _namespace(finding)
    requested, used, limited = (_pairs(found[k]) for k in ("requested", "used", "limited"))
    resource = next(iter(limited), None)
    if resource is None:
        return False
    finding.type = "QuotaExceeded"
    finding.cause = (
        f"ResourceQuota {quota} allows {resource}={limited[resource]} and "
        f"{used.get(resource, '?')} is in use; a new pod needs {requested.get(resource, '?')} more"
    )
    finding.certainty = Certainty.HIGH
    finding.fix = (
        f"Raise {resource} in ResourceQuota {quota}, or free what other workloads in the "
        "namespace hold"
    )
    hard = {
        name: _raised(
            name,
            used.get(name, ""),
            requested.get(name, ""),
            _missing_pods(bundle, finding.workload or ""),
        )
        or f"<new-{name.replace('.', '-')}>"
        for name in limited
    }
    values = ",".join(f'"{name}":"{value}"' for name, value in hard.items())
    finding.commands[0:0] = [
        f"kubectl patch resourcequota {quota} -n {ns} --type merge "
        f'-p \'{{"spec":{{"hard":{{{values}}}}}}}\'',
        f"kubectl describe resourcequota {quota} -n {ns}",
    ]
    _retry_now(finding, event)
    finding.details.update(quota=quota, resource=resource)
    return True


def _quota_needs_fields(finding: Finding, bundle: EvidenceBundle, event: EventRecord) -> bool:
    found = _QUOTA_MUST.search(event.message)
    if not found:
        return False
    fields = [f for f in found["fields"].split(",") if f]
    finding.type = "QuotaExceeded"
    finding.cause = (
        f"ResourceQuota {found['quota']} requires every container to set {', '.join(fields)}; "
        "this workload does not"
    )
    finding.certainty = Certainty.HIGH
    finding.fix = "Set the missing requests and limits on the workload's containers"
    workload = finding.workload or ""
    if workload.split("/")[0] in _SETTABLE:
        flags: dict[str, list[str]] = {}
        for field in fields:
            group, _, name = field.partition(".")
            flags.setdefault(group, []).append(f"{name}=<{name}-{group[:-1]}>")
        options = " ".join(f"--{group}={','.join(v)}" for group, v in sorted(flags.items()))
        finding.commands.insert(
            0, f"kubectl set resources {target(workload)} {options} -n {_namespace(finding)}"
        )
    return True


def _limit_range(finding: Finding, bundle: EvidenceBundle, event: EventRecord) -> bool:
    over, under = _LIMIT_MAX.search(event.message), _LIMIT_MIN.search(event.message)
    found = over or under
    if not found:
        return False
    resource, what, asked = found["resource"], found["what"], found["asked"]
    bound = found["max"] if over else found["min"]
    finding.type = "LimitRangeRejected"
    finding.cause = (
        f"The namespace's LimitRange allows {'at most' if over else 'at least'} {bound} "
        f"{resource} per {found['per'].lower()}; this one has a {what} of {asked}"
    )
    finding.certainty = Certainty.HIGH
    finding.fix = f"Set the {resource} {what} to {bound}, or change the LimitRange"
    workload = finding.workload or ""
    ns = _namespace(finding)
    if workload.split("/")[0] in _SETTABLE:
        # A request above the maximum also needs the limit lowered, and the other way round.
        flags = (
            f"--limits={resource}={bound}" if what == "limit" else f"--requests={resource}={bound}"
        )
        if over and what == "request":
            flags = f"--requests={resource}={bound} --limits={resource}={bound}"
        finding.commands.insert(0, f"kubectl set resources {target(workload)} {flags} -n {ns}")
    finding.commands.append(f"kubectl describe limitrange -n {ns}")
    return True


def _service_account(finding: Finding, bundle: EvidenceBundle, event: EventRecord) -> bool:
    found = _SERVICE_ACCOUNT.search(event.message)
    if not found:
        return False
    name, ns = found["name"], found["namespace"]
    finding.type = "ServiceAccountMissing"
    finding.cause = f"ServiceAccount {name} does not exist in {ns}; the pods are set to run as it"
    finding.certainty = Certainty.HIGH
    finding.fix = f"Create ServiceAccount {name}, or correct serviceAccountName in the pod template"
    finding.commands.insert(0, f"kubectl create serviceaccount {name} -n {ns}")
    _retry_now(finding, event)
    finding.verify = [f"kubectl get serviceaccount {name} -n {ns}"]
    return True


_WHY: list[tuple[str, str]] = [
    (r'service "([^"]+)" not found', "its Service {0} does not exist"),
    (r'no endpoints available for service "([^"]+)"', "its Service {0} has no ready pods"),
    (r"connection refused", "it refuses connections"),
    (r"context deadline exceeded|timeout|timed out", "it does not answer in time"),
    (r"x509", "its certificate is not trusted"),
]


def _webhook_unreachable(finding: Finding, bundle: EvidenceBundle, event: EventRecord) -> bool:
    found = _WEBHOOK_CALL.search(event.message)
    if not found:
        return False
    name = found["webhook"]
    why = "the call fails"
    for pattern, text in _WHY:
        if hit := re.search(pattern, found["why"], re.IGNORECASE):
            why = text.format(*hit.groups())
            break
    finding.type = "WebhookUnreachable"
    finding.cause = (
        f"Admission webhook {name} must approve every new pod, and {why}; "
        "the API server refuses the pods"
    )
    finding.certainty = Certainty.HIGH
    finding.fix = (
        "Bring the webhook's backend back. Until then, let pods through by setting its "
        "failurePolicy to Ignore"
    )
    config = next((w for w in bundle.webhooks if name in w.webhooks), None)
    if config:
        index = config.webhooks.index(name)
        finding.commands.insert(
            0,
            f"kubectl patch {config.kind} {config.name} --type json -p "
            f'\'[{{"op":"replace","path":"/webhooks/{index}/failurePolicy","value":"Ignore"}}]\'',
        )
        finding.details["configuration"] = f"{config.kind}/{config.name}"
        _retry_now(finding, event)
    else:
        finding.commands.insert(
            0, "kubectl get validatingwebhookconfigurations,mutatingwebhookconfigurations"
        )
    finding.details["webhook"] = name
    return True


def _webhook_denied(finding: Finding, bundle: EvidenceBundle, event: EventRecord) -> bool:
    found = _WEBHOOK_DENY.search(event.message)
    if not found:
        return False
    finding.type = "AdmissionDenied"
    finding.cause = f"Admission webhook {found['webhook']} rejects the pod: {_short(found['why'])}"
    finding.certainty = Certainty.HIGH
    finding.fix = "Change the pod template so it meets the policy the webhook names"
    _offer_edit(finding)
    return True


def _pod_security(finding: Finding, bundle: EvidenceBundle, event: EventRecord) -> bool:
    found = _POD_SECURITY.search(event.message)
    if not found:
        return False
    finding.type = "PodSecurityViolation"
    finding.cause = (
        f"The namespace enforces the '{found['level']}' Pod Security level and the pod "
        f"breaks it: {_short(found['why'])}"
    )
    finding.certainty = Certainty.HIGH
    finding.fix = "Set the securityContext fields the message names in the pod template"
    _offer_edit(finding)
    return True


def _offer_edit(finding: Finding) -> None:
    workload = finding.workload or ""
    if workload.split("/")[0] in _SETTABLE:
        finding.commands.insert(0, f"kubectl edit {target(workload)} -n {_namespace(finding)}")


_Explainer = Callable[[Finding, EvidenceBundle, EventRecord], bool]
_EXPLAINERS: list[_Explainer] = [
    _quota,
    _quota_needs_fields,
    _limit_range,
    _service_account,
    _webhook_unreachable,
    _webhook_denied,
    _pod_security,
]
