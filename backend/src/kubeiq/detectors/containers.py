"""Container failures: CrashLoopBackOff, OOMKilled, image pull and config errors."""

import json
import re
from collections.abc import Iterator
from dataclasses import dataclass, field
from shlex import quote

from kubeiq.collectors.models import (
    ContainerSnapshot,
    EventRecord,
    EvidenceBundle,
    NearbyTag,
    PodSnapshot,
)
from kubeiq.collectors.pods import outlasted_crash
from kubeiq.detectors import applog, changes, rbac
from kubeiq.detectors.commands import (
    image_repository,
    placeholder,
    raised_memory,
    running_image,
    target,
)
from kubeiq.detectors.helpers import events_for, has_env, logs_for, workload_of
from kubeiq.detectors.models import Certainty, Finding, Severity
from kubeiq.detectors.patterns import match_logs
from kubeiq.detectors.registry import detector

_EXIT_CODES: dict[int, tuple[str, str, Certainty]] = {
    126: (
        "Container command is not executable",
        "Check the entrypoint file permissions in the image",
        Certainty.HIGH,
    ),
    127: (
        "Container command not found in the image",
        "Fix the command/args or the image entrypoint",
        Certainty.HIGH,
    ),
    139: (
        "Process crashed (segmentation fault)",
        "Check native dependencies and the image architecture",
        Certainty.MEDIUM,
    ),
}

_PULL_ERRORS = {"ErrImagePull", "ImagePullBackOff", "InvalidImageName", "ErrImageNeverPull"}


def _kubectl_ns(pod: PodSnapshot) -> str:
    return f"-n {pod.namespace}"


@detector("crashloop")
def detect_crashloop(bundle: EvidenceBundle) -> list[Finding]:
    findings = []
    for pod in bundle.unhealthy_pods:
        # Init containers included: a crashing init container blocks the whole pod.
        for c in pod.containers:
            completed = c.init and c.state == "terminated" and c.exit_code == 0
            crashing = (
                c.reason == "CrashLoopBackOff"
                or (c.restart_count > 0 and c.state != "running" and not completed)
                or _between_crashes(bundle, pod, c)
            )
            if not crashing or c.last_reason == "OOMKilled":
                continue
            findings.append(_crashloop_finding(bundle, pod, c))
    return findings


def _between_crashes(bundle: EvidenceBundle, pod: PodSnapshot, c: ContainerSnapshot) -> bool:
    """A crash loop seen in the moment its container runs again, before the next crash.

    Kubernetes must have backed off this container, and the new run must not have outlasted the
    crash yet. Killed containers (137, 143) are left to the probe and memory rules."""
    if c.state != "running" or c.restart_count == 0 or c.last_exit_code in {None, 0, 137, 143}:
        return False
    if outlasted_crash(c, bundle.collected_at):
        return False
    return any(
        e.reason == "BackOff"
        and "restarting failed container" in e.message
        and (" in pod " not in e.message or f"container {c.name} in pod " in e.message)
        for e in events_for(bundle, pod.ref)
    )


def _crashloop_finding(bundle: EvidenceBundle, pod: PodSnapshot, c: ContainerSnapshot) -> Finding:
    exit_code = c.last_exit_code if c.last_exit_code is not None else c.exit_code
    finding = Finding(
        detector="crashloop",
        type="CrashLoopBackOff",
        severity=Severity.CRITICAL,
        resource=pod.ref,
        workload=workload_of(pod),
        summary=(
            f"{'Init container' if c.init else 'Container'} '{c.name}' keeps crashing "
            f"({c.restart_count} restarts, last exit code {exit_code})"
            + (", so the app containers cannot start" if c.init else "")
        ),
        evidence=[e.ref for e in events_for(bundle, pod.ref) if e.reason == "BackOff"],
        details={
            "container": c.name,
            "init": c.init,
            "exit_code": exit_code,
            "restarts": c.restart_count,
        },
        commands=[
            f"kubectl logs {pod.name} -c {c.name} --previous {_kubectl_ns(pod)}",
            f"kubectl describe pod {pod.name} {_kubectl_ns(pod)}",
        ],
    )

    for excerpt in logs_for(bundle, pod, c.name):
        matches = match_logs(excerpt.lines)
        if not matches:
            continue
        best = matches[0]
        finding.cause, finding.fix, finding.certainty = (
            best.cause,
            best.pattern.fix.format(best.value or ""),
            best.pattern.certainty,
        )
        finding.evidence.append(
            f"{excerpt.ref}{'@previous' if excerpt.previous else ''}#L{best.line_number + 1}"
        )
        finding.details["log_line"] = best.line
        if best.pattern.key == "missing_env" and best.value:
            _refine_missing_env(finding, pod, c, best.value)
        if best.pattern.key == "dns_host" and best.value:
            refine_unresolved_host(finding, bundle, pod, c, best.value, excerpt.lines)
        if best.pattern.key == "forbidden":
            rbac.refine_forbidden(finding, best.line, pod.namespace)
        return finding

    if exit_code in _EXIT_CODES:
        finding.cause, finding.fix, finding.certainty = _EXIT_CODES[exit_code]
        return finding
    explain_from_log(finding, bundle, pod, c)
    return finding


def explain_from_log(
    finding: Finding, bundle: EvidenceBundle, pod: PodSnapshot, c: ContainerSnapshot
) -> None:
    """No known pattern: quote the line the app died on. Medium certainty, so a model still
    looks deeper when one is configured."""
    for excerpt in logs_for(bundle, pod, c.name):
        found = applog.error_line(excerpt.lines)
        if not found:
            continue
        number, line = found
        exit_code = finding.details.get("exit_code")
        finding.cause = applog.quote(line)
        finding.certainty = Certainty.MEDIUM
        finding.details["log_line"] = line
        finding.evidence.append(
            f"{excerpt.ref}{'@previous' if excerpt.previous else ''}#L{number + 1}"
        )
        kind = "Init container" if c.init else "Container"
        finding.summary = f"{kind} '{c.name}' exits with code {exit_code}: {finding.cause}"
        configmaps = applog.mounted_configmaps(pod, c)
        workload = finding.workload or pod.ref
        if applog.is_config_error(line) and configmaps:
            ns = _kubectl_ns(pod)
            names = " or ".join(configmaps)
            finding.fix = (
                f"The app rejects its configuration. Correct the value in ConfigMap {names}, "
                "then restart the workload"
            )
            restart = (
                [f"kubectl rollout restart {target(workload)} {ns}"]
                if workload.split("/")[0] in {"Deployment", "StatefulSet", "DaemonSet"}
                else []
            )
            finding.commands[0:0] = [
                *(f"kubectl edit configmap {name} {ns}" for name in configmaps),
                *restart,
            ]
        else:
            finding.fix = "The app stops with this error. Fix what it names, then redeploy"
        return


def refine_unresolved_host(
    finding: Finding,
    bundle: EvidenceBundle,
    pod: PodSnapshot,
    c: ContainerSnapshot,
    host: str,
    lines: list[str],
) -> None:
    """A bare name (or name.namespace) is a Service in the cluster: say whether it exists."""
    parts = host.split(".")
    in_cluster = len(parts) == 1 or host.endswith((".svc", ".svc.cluster.local"))
    if not in_cluster and len(parts) != 2:
        return  # an outside name: DNS or egress, which rules cannot tell apart
    name = parts[0]
    namespace = parts[1] if len(parts) > 1 else pod.namespace
    if namespace != pod.namespace and bundle.scope.namespace:
        return  # the other namespace was not collected
    if any(s.name == name and s.namespace == namespace for s in bundle.services):
        return
    who = f"Init container '{c.name}'" if c.init else f"Container '{c.name}'"
    finding.cause = f"{who} cannot resolve {host}: no Service named {name} in {namespace}"
    finding.certainty = Certainty.HIGH
    finding.fix = (
        f"Deploy what provides {name} (its Service is missing), or correct the hostname in "
        "the app's config if the Service has another name"
    )
    ns = f"-n {namespace}"
    port = next(
        (m.group(1) for line in lines if (m := re.search(rf"{re.escape(host)}:(\d{{2,5}})", line))),
        None,
    )
    commands = [f"kubectl get services {ns}"]
    if port:
        commands.insert(0, f"kubectl create service clusterip {name} --tcp={port}:{port} {ns}")
    finding.commands[0:0] = commands
    finding.verify = [f"kubectl get service {name} {ns}"]


def _refine_missing_env(
    finding: Finding, pod: PodSnapshot, c: ContainerSnapshot, name: str
) -> None:
    if has_env(c, name):
        finding.cause = (
            f"{name} is defined in the pod spec but the app reports it as missing or empty"
        )
        finding.fix = f"Check that the Secret/ConfigMap key behind {name} exists and has a value"
        finding.certainty = Certainty.MEDIUM
    elif c.env_from:
        finding.fix = (
            f"{name} is not in the container env; check that {', '.join(c.env_from)} contains it"
        )
        finding.certainty = Certainty.MEDIUM
    else:
        finding.commands.insert(
            0,
            f"kubectl set env {target(finding.workload or pod.ref)} {name}={placeholder(name)} "
            f"-c {c.name} {_kubectl_ns(pod)}",
        )
        finding.change = changes.missing_env(finding.workload or pod.ref, c, name)


@detector("oom")
def detect_oom(bundle: EvidenceBundle) -> list[Finding]:
    findings = []
    for pod in bundle.unhealthy_pods:
        for c in pod.containers:
            if "OOMKilled" not in (c.reason, c.last_reason):
                continue
            limit = c.limits.get("memory")
            workload = workload_of(pod)
            raised = raised_memory(limit)
            commands = [f"kubectl describe pod {pod.name} {_kubectl_ns(pod)}"]
            if raised:
                commands.insert(
                    0,
                    f"kubectl set resources {target(workload)} -c {c.name} "
                    f"--limits=memory={raised} {_kubectl_ns(pod)}",
                )
            findings.append(
                Finding(
                    detector="oom",
                    type="OOMKilled",
                    severity=Severity.CRITICAL,
                    resource=pod.ref,
                    workload=workload,
                    summary=f"Container '{c.name}' was killed for using too much memory",
                    cause=(
                        f"Memory limit {limit} is too low (container OOMKilled)"
                        if limit
                        else "Container ran out of memory (no memory limit set)"
                    ),
                    certainty=Certainty.HIGH,
                    fix=(
                        f"Raise the memory limit to {raised}. If it is killed again, raise it "
                        "further or reduce the app's memory usage"
                        if raised
                        else "Set memory requests/limits and check node memory pressure"
                    ),
                    commands=commands,
                    change=changes.resource(workload, c, "limits", "memory", raised)
                    if raised
                    else None,
                    details={
                        "container": c.name,
                        "memory_limit": limit,
                        "memory_request": c.requests.get("memory"),
                        "restarts": c.restart_count,
                    },
                )
            )
    return findings


_NOT_FOUND = "not found in the registry"
_REFUSED = "the repository is not there, or the pull secret is missing or no longer valid"


def _failed_pulls(
    bundle: EvidenceBundle,
) -> Iterator[tuple[PodSnapshot, ContainerSnapshot, list[EventRecord], str]]:
    for pod in bundle.unhealthy_pods:
        for c in pod.containers:
            if c.reason in _PULL_ERRORS:
                events = [
                    e
                    for e in events_for(bundle, pod.ref)
                    if e.reason in {"Failed", "ErrImagePull", "InspectFailed"}
                ]
                yield pod, c, events, " ".join([c.message or "", *(e.message for e in events)])


def unknown_tags(bundle: EvidenceBundle) -> list[str]:
    """Images whose tag does not exist and for which no running container suggests another: the
    ones worth asking the registry about."""
    images = []
    for _, c, _, text in _failed_pulls(bundle):
        if _NOT_FOUND not in _classify_pull_error(c, text)[0]:
            continue
        if running_image(bundle, image_repository(c.image), exclude=c.image) is None:
            images.append(c.image)
    return list(dict.fromkeys(images))


@detector("image_pull")
def detect_image_pull(bundle: EvidenceBundle) -> list[Finding]:
    findings = []
    for pod, c, events, text in _failed_pulls(bundle):
        cause, fix, certainty = _classify_pull_error(c, text)
        workload = workload_of(pod)
        pull = _pull_fix(bundle, pod, c, workload, cause)
        details = {"container": c.name, "image": c.image, "message": text.strip()[:500]}
        if pull.registry:
            details["registry"] = pull.registry
        if pull.suggested:
            details["suggested"] = pull.suggested
        findings.append(
            Finding(
                detector="image_pull",
                type="ImagePullBackOff",
                severity=Severity.CRITICAL,
                resource=pod.ref,
                workload=workload,
                summary=f"Container '{c.name}' cannot pull image {c.image}",
                cause=cause,
                certainty=certainty,
                fix=pull.fix or fix,
                evidence=[e.ref for e in events],
                commands=[
                    *pull.commands,
                    f"kubectl describe pod {pod.name} {_kubectl_ns(pod)}",
                ],
                change=pull.change,
                details=details,
            )
        )
    return findings


@dataclass(frozen=True)
class _PullFix:
    commands: list[str] = field(default_factory=list)
    change: changes.SetImage | None = None
    fix: str | None = None  # instead of the general advice
    registry: str | None = None  # what the registry said, as evidence
    suggested: str | None = None  # the tag in the command, when it is only a suggestion


def _pull_fix(
    bundle: EvidenceBundle, pod: PodSnapshot, c: ContainerSnapshot, workload: str, cause: str
) -> _PullFix:
    ns = _kubectl_ns(pod)
    if _REFUSED in cause:
        return _PullFix()  # two different fixes, and nothing here says which
    if "pull secret" in cause:
        registry = c.image.split("/")[0] if "." in c.image.split("/")[0] else "docker.io"
        patch = json.dumps(
            {"spec": {"template": {"spec": {"imagePullSecrets": [{"name": "regcred"}]}}}},
            separators=(",", ":"),
        )
        return _PullFix(
            [
                f"kubectl create secret docker-registry regcred --docker-server={quote(registry)} "
                f"--docker-username=<registry-username> --docker-password=<registry-password> {ns}",
                f"kubectl patch {target(workload)} {ns} -p '{patch}'",
            ]
        )
    if _NOT_FOUND not in cause and "Invalid image" not in cause:
        return _PullFix()
    repository = image_repository(c.image)
    # Kubernetes takes almost any text as an image name, and people paste this into a shell.
    own = running_image(bundle, repository, exclude=c.image, workload=workload)
    running = own or running_image(bundle, repository, exclude=c.image)
    near = None if running else next((n for n in bundle.nearby_tags if n.image == c.image), None)
    suggested = near.tag if near and near.compatible else None
    if running:
        image = quote(running)
    elif suggested:
        image = quote(f"{repository}:{suggested}")
    else:
        image = f"{quote(repository)}:<existing-tag>"
    return _PullFix(
        [f"kubectl set image {target(workload)} {c.name}={image} {ns}"],
        changes.image(workload, c, running, suggested),
        _tag_advice(near) if near else _running_advice(running, bool(own)),
        _registry_says(near) if near else None,
        suggested,
    )


def _running_advice(running: str | None, own: bool) -> str | None:
    """A tag another pod runs is a suggestion too: say where it was seen, so nobody takes a
    neighbour's debug build, or last week's version, for the answer."""
    if running is None:
        return None
    where = "The other pods of this workload run" if own else "Another pod in the namespace runs"
    return (
        f"{where} {running}. This is a suggestion: it may be an older version, so check that it "
        "is the one you want before you set it"
    )


def _tag_advice(near: NearbyTag) -> str | None:
    """A tag from a registry is a suggestion: only a person knows which version was meant."""
    if near.tag is None:
        return None
    if near.compatible:
        return (
            f"The tag {near.tag} exists in {near.registry} and is the closest to {near.wanted}. "
            "This is a suggestion: check that it is the version you want before you set it"
        )
    return (
        f"Set a tag that exists. The closest in {near.registry} is {near.tag}, which is a "
        f"different major version from {near.wanted}: check that your app works with it first"
    )


def _registry_says(near: NearbyTag) -> str:
    if near.exists:
        return f"{near.registry} has the tag {near.wanted} of {near.repository} now"
    count = f"{near.read} tags" if near.complete else f"the first {near.read} tags"
    closest = f"The closest is {near.tag}" if near.tag else "None of them is close to it"
    return f"{near.wanted} is not among {count} of {near.repository} in {near.registry}. {closest}"


def _classify_pull_error(c: ContainerSnapshot, text: str) -> tuple[str, str, Certainty]:
    if c.reason == "InvalidImageName":
        return (
            f"Invalid image name: {c.image}",
            "Fix the image field in the pod spec",
            Certainty.HIGH,
        )
    missing = re.search(r"(?i)not found|manifest unknown|does not exist|no such manifest", text)
    refused = re.search(
        r"(?i)may require|unauthorized|authentication required|denied|forbidden|insufficient_scope"
        r"|authorization failed",
        text,
    )
    if missing and refused:
        # A registry gives one answer for "not there" and "not for you", so neither is known.
        return (
            f"The registry refused {c.image}: {_REFUSED}",
            "Check that the image name is right and that the pull secret is still valid",
            Certainty.MEDIUM,
        )
    if missing:
        return (
            f"Image {c.image} {_NOT_FOUND} (wrong tag or name)",
            "Set the full image name with a tag that exists in the registry",
            Certainty.HIGH,
        )
    if re.search(r"(?i)unauthorized|authentication required|denied|forbidden|401|403", text):
        return (
            f"Registry denied pulling {c.image} (missing or invalid pull secret)",
            "Create an imagePullSecret with valid registry credentials and reference it in the pod",
            Certainty.HIGH,
        )
    if re.search(r"(?i)no such host|i/o timeout|connection refused|dial tcp|tls", text):
        return (
            "Node cannot reach the image registry",
            "Check node egress, proxy settings, DNS and the registry address",
            Certainty.MEDIUM,
        )
    return (
        f"Image {c.image} cannot be pulled",
        "Check the image name, tag and registry access",
        Certainty.LOW,
    )


_CONFIG_ERRORS: list[tuple[str, str, str]] = [
    (
        r"couldn't find key (\S+) in (Secret|ConfigMap) ([\w.-]+)/([\w.-]+)",
        "{1} {3} is missing key '{0}'",
        "Add key '{0}' to {1} {3}, or fix the key name in the pod spec",
    ),
    (
        r"(secret|configmap) \"([\w.-]+)\" not found",
        "{0} {1} does not exist",
        "Create the {0} '{1}' in this namespace, or fix its name in the pod spec",
    ),
    (
        r"runAsNonRoot and image will run as root",
        "Image runs as root but runAsNonRoot is required",
        "Set runAsUser to a non-zero UID or use an image built to run as non-root",
    ),
]


_KINDS = {"secret": "Secret", "configmap": "ConfigMap"}


@detector("container_config")
def detect_config_errors(bundle: EvidenceBundle) -> list[Finding]:
    findings = []
    for pod in bundle.unhealthy_pods:
        for c in pod.containers:
            if c.reason != "CreateContainerConfigError":
                continue
            message = c.message or ""
            finding = Finding(
                detector="container_config",
                type="CreateContainerConfigError",
                severity=Severity.CRITICAL,
                resource=pod.ref,
                workload=workload_of(pod),
                summary=f"Container '{c.name}' cannot be created: {message[:200]}",
                commands=[f"kubectl describe pod {pod.name} {_kubectl_ns(pod)}"],
                details={"container": c.name, "message": message},
            )
            for pattern, cause, fix in _CONFIG_ERRORS:
                found = re.search(pattern, message, re.IGNORECASE)
                if not found:
                    continue
                groups = [_KINDS.get(g.lower(), g) for g in found.groups()]
                finding.cause, finding.fix = cause.format(*groups), fix.format(*groups)
                finding.certainty = Certainty.HIGH
                finding.commands[0:0] = _config_fix_commands(groups, pod)
                break
            findings.append(finding)
    return findings


def _config_fix_commands(groups: list[str], pod: PodSnapshot) -> list[str]:
    ns = _kubectl_ns(pod)
    workload = workload_of(pod)
    # The kubelet retries config errors on its own; a restart just makes it immediate.
    restart = (
        [f"kubectl rollout restart {target(workload)} {ns}"]
        if workload.split("/")[0] in {"Deployment", "StatefulSet", "DaemonSet"}
        else []
    )
    if len(groups) == 4:  # missing key: [key, kind, namespace, name]
        key, kind, _, name = groups
        field = "stringData" if kind == "Secret" else "data"
        return [
            f"kubectl patch {kind.lower()} {name} {ns} --type merge "
            f'-p \'{{"{field}":{{"{key}":"{placeholder(key)}"}}}}\'',
            *restart,
        ]
    if len(groups) == 2:  # missing object: [kind, name]
        kind, name = groups
        create = "secret generic" if kind == "Secret" else "configmap"
        return [f"kubectl create {create} {name} {ns} --from-literal=<key>=<value>", *restart]
    return []
