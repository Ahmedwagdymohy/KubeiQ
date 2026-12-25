"""What most likely ended an incident, and what may be said about it.

The same honesty as "Broke ... after" (changes/relate.py). "Fixed by" is said only when all of
this holds: the change was made after the problem began and it was gone soon after, it can fix
this kind of problem, the pods that are healthy now run or read it, no other such change
was made at about the same time, and nothing shows that the problem was over before it. Otherwise
the changes are listed as what came before, and when there are none, nobody knows.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta

from kubeiq.changes import relate, spec
from kubeiq.changes.cluster import KUBEIQ_MANAGER, Found, revision_of
from kubeiq.changes.journal import aware
from kubeiq.changes.models import Change, ChangeDetail
from kubeiq.changes.service import Since
from kubeiq.collectors.models import EvidenceBundle, PodSnapshot, make_ref
from kubeiq.db.models import AuditEvent
from kubeiq.detectors.commands import image_repository
from kubeiq.detectors.helpers import workload_of
from kubeiq.detectors.models import Incident
from kubeiq.memory.models import Outcome, Step
from kubeiq.security.redaction import redact
from kubeiq.security.text import tidy
from kubeiq.usage.quantity import parse as quantity

MAX_STEPS = 5
SLACK = timedelta(seconds=10)
# How long pods may take to come up again. Two changes closer than this cannot be told apart.
SETTLE = timedelta(minutes=10)
WINDOW = relate.WINDOW  # older changes did not end it

_KIND_OF = {
    "deployments": "Deployment",
    "statefulsets": "StatefulSet",
    "daemonsets": "DaemonSet",
    "configmaps": "ConfigMap",
    "secrets": "Secret",
    "services": "Service",
    "serviceaccounts": "ServiceAccount",
    "persistentvolumeclaims": "PersistentVolumeClaim",
    "ingresses": "Ingress",
    "resourcequotas": "ResourceQuota",
    "limitranges": "LimitRange",
    "storageclasses": "StorageClass",
    "roles": "Role",
    "rolebindings": "RoleBinding",
    "horizontalpodautoscalers": "HorizontalPodAutoscaler",
    "cronjobs": "CronJob",
    "jobs": "Job",
    "pods": "Pod",
    "nodes": "Node",
    "validatingwebhookconfigurations": "ValidatingWebhookConfiguration",
    "mutatingwebhookconfigurations": "MutatingWebhookConfiguration",
}
_KIND_OF |= {kind.lower(): kind for kind in _KIND_OF.values()}
# What the journal follows by itself: an edit of these that it did not see changed nothing.
_JOURNALED = {"Deployment", "StatefulSet", "DaemonSet", "ConfigMap", "Node"}
# How KubeiQ signs its own writes: Cluster Manager, and Apply Fix.
_KUBEIQ = {KUBEIQ_MANAGER, "kubeiq-apply-fix"}
FIX, UNDO = "k8s.fix", "k8s.fix.undo"
# Things people do in KubeiQ that change nothing in the cluster.
_LOOKING = {"k8s.exec", "k8s.files", "k8s.download"}
_DOING = {
    "k8s.create": ("creating {}", "{} was created"),
    "k8s.delete": ("deleting {}", "{} was deleted"),
    "k8s.scale": ("scaling {}", "{} was scaled"),
    "k8s.restart": ("restarting {}", "{} was restarted"),
    "k8s.trigger": ("running {}", "{} was started by hand"),
    "k8s.suspend": ("suspending {}", "{} was suspended"),
    "k8s.resume": ("resuming {}", "{} was resumed"),
    "k8s.cordon": ("cordoning {}", "{} was cordoned"),
    "k8s.uncordon": ("uncordoning {}", "{} was uncordoned"),
    "k8s.drain": ("draining {}", "{} was drained"),
    FIX: ("applying a fix to {}", "A fix was applied to {}"),
    UNDO: ("undoing a fix on {}", "A fix on {} was undone"),
}


@dataclass
class Resolution:
    outcome: Outcome
    steps: list[Step]  # the fix first, then the newest


@dataclass
class _Candidate:
    step: Step
    fits: bool  # this kind of change can end this kind of problem
    direct: bool  # what is healthy now runs or reads it


# --- who made it, from the audit log -------------------------------------------------------


def audited_ref(audit: AuditEvent) -> str | None:
    """The object an audit record is about: "deployments/web", or a ref."""
    parts = [p for p in (audit.target or "").split("/") if p]
    if len(parts) < 2:
        return None
    kind = next((_KIND_OF[p.lower()] for p in parts[:-1] if p.lower() in _KIND_OF), None)
    return make_ref(kind, None if kind == "Node" else audit.namespace, parts[-1]) if kind else None


def _changes_cluster(audit: AuditEvent) -> bool:
    return bool(audit.ok) and audit.action.startswith("k8s.") and audit.action not in _LOOKING


def _credit(found: Found, audits: list[AuditEvent]) -> AuditEvent | None:
    """The change as KubeiQ made it: then the person is known, and the exact time."""
    change = found.change
    if found.manager and found.manager not in _KUBEIQ:
        return None  # another tool wrote it, whatever someone did here at the same time
    since = (change.since or change.at) - SLACK
    for audit in audits:
        if (
            _changes_cluster(audit)
            and audited_ref(audit) == change.ref
            and since <= aware(audit.created_at) <= change.at + SLACK
        ):
            change.by, change.via = audit.username, None
            if change.since is not None:
                change.at, change.since = aware(audit.created_at), None
            return audit
    return None


def _undone(audits: list[AuditEvent], start: datetime) -> set[int]:
    """Fixes applied during the incident and taken back, with what took them back: together they
    changed nothing. Undoing a fix from before it began can be what ended it, and stays."""
    applied: dict[str, list[AuditEvent]] = {}
    ignored: set[int] = set()
    for audit in sorted(audits, key=lambda a: (aware(a.created_at), a.id)):
        ref = audited_ref(audit)
        if ref is None or not audit.ok:
            continue
        if audit.action == FIX:
            applied.setdefault(ref, []).append(audit)
        elif audit.action == UNDO and applied.get(ref):
            fix = applied[ref].pop()
            if aware(fix.created_at) >= start:
                ignored |= {fix.id, audit.id}
    return ignored


# --- in words ------------------------------------------------------------------------------


def _detail(detail: ChangeDetail, alone: bool) -> str:
    what = spec._the(detail)
    if alone:  # one container: its name says nothing
        what = what.rsplit(" of ", 1)[0] if detail.part != "env" else what.split(" in ")[0]
    before, after = detail.before, detail.after
    if detail.action == "removed":
        return f"removing {what}"
    if detail.part == "image" and before and after:
        if image_repository(before) == image_repository(after):
            before, after = spec.tag_of(before) or before, spec.tag_of(after) or after
        return f"changing {what} from {before} to {after}"
    if detail.action == "added":
        value = f" to {after}" if detail.part == "resources" and after else ""
        return f"{'setting' if value else 'adding'} {what}{value}"
    verb = "changing"
    if detail.part == "resources" and before and after and quantity(before) and quantity(after):
        verb = "raising" if quantity(after) > quantity(before) else "lowering"
    return f"{verb} {what}" + (f" to {after}" if after and len(after) <= 40 else "")


def how(change: Change, details: list[ChangeDetail], alone: bool = False) -> str:
    """The change as what someone did: "raising the memory limit of app to 512Mi"."""
    name = change.ref.split("/")[-1]
    first = details[0] if details else None
    if change.kind == "config":
        if first and first.what == "ConfigMap":
            return f"deleting ConfigMap {name}"
        keys = [d.what.removeprefix("Key ") for d in details]
        if len(keys) == 1 and first:
            verb = {"added": "adding", "removed": "removing"}.get(first.action, "changing")
            return f"{verb} key {keys[0]} in ConfigMap {name}"
        return f"changing {len(keys)} keys in ConfigMap {name}" if keys else f"editing {name}"
    if change.kind == "restart":
        return f"restarting {name}"
    if change.kind == "scale" and first:
        span = f"from {first.before} to {first.after}" if first.before else f"to {first.after}"
        return f"scaling {name} {span} replicas"
    if change.kind == "node" and first:
        verb = {
            "joined the cluster": "adding",
            "left the cluster": "removing",
            "was cordoned": "cordoning",
            "was uncordoned": "uncordoning",
        }.get(first.what, "changing")
        return f"{verb} node {name}"
    if first is None:
        return f"changing {name}"
    more = len(details) - 1
    rest = f", with {more} more field{'' if more == 1 else 's'} changed" if more else ""
    return _detail(first, alone) + rest


def _telling_first(incident: Incident, details: list[ChangeDetail]) -> list[ChangeDetail]:
    """The field the diagnosis is about before the ones that came along with it."""
    root = incident.root
    said = f"{root.cause or ''} {root.summary}"

    def rank(detail: ChangeDetail) -> int:
        name = detail.what.removeprefix("Key ").split(" in ")[0]
        if detail.part in {"env", "config"} and name in said:
            return 0
        if root.type == "OOMKilled":
            return 0 if detail.what.startswith("Memory") else 2
        if detail.part in relate._FITS.get(root.type, set()):
            return 0
        if root.type.endswith("ProbeFailed") and detail.part == "probe":
            return 0
        return 1

    return sorted(details, key=rank)


# --- how each change relates to what is healthy now ----------------------------------------


def _pods(since: Since, incident: Incident, bundle: EvidenceBundle) -> list[PodSnapshot]:
    refs = {w.ref for w in since.target.workloads} | {incident.workload}
    return [p for p in bundle.pods if workload_of(p) in refs and p.phase not in {"Succeeded"}]


def _started_after(pod: PodSnapshot, at: datetime) -> bool:
    times = [pod.created_at, *(c.started_at for c in pod.containers if not c.init)]
    return any(t is not None and t >= at - relate._SLACK for t in times)


def _direct(found: Found, incident: Incident, pods: list[PodSnapshot]) -> bool:
    change = found.change
    if change.kind in {"rollout", "restart"}:
        if not pods:
            return False
        if found.revision and all(revision_of(p) for p in pods):
            return all(revision_of(p) == found.revision for p in pods)
        return all(p.created_at is not None and _started_after(p, change.at) for p in pods)
    if change.kind == "config":
        return bool(pods) and (found.mounted or all(_started_after(p, change.at) for p in pods))
    if change.kind == "node":
        name = change.ref.split("/", 1)[1]
        return change.ref == incident.workload or any(
            p.node == name and _started_after(p, change.at) for p in pods
        )
    return change.kind == "scale" and change.ref == incident.workload


def _cures(incident: Incident, found: Found) -> bool:
    """Whether this kind of change can end this kind of problem. Stricter than what can cause it:
    less memory never cured running out of it."""
    if found.change.kind == "restart" or not relate.fits(incident, found):
        return False
    if incident.root.type != "OOMKilled":
        return True
    more = any(
        d.what.startswith("Memory limit")
        and (d.action == "removed" or quantity(d.after) > quantity(d.before) > 0)
        for d in found.change.details
    )
    return more or bool(found.parts & {"image", "env", "config", "command"})


def _from_change(
    found: Found,
    incident: Incident,
    since: Since,
    pods: list[PodSnapshot],
    ignored: set[int],
) -> _Candidate | None:
    fits = _cures(incident, found)
    if found.change.kind == "node" and not fits:
        return None  # some node, somewhere: nothing ties it to this
    audit = _credit(found, since.audits)
    if audit is not None and audit.id in ignored:
        return None
    change = found.change
    details = _telling_first(incident, change.details)
    alone = bool(pods) and all(len(p.containers) == 1 for p in pods)
    step = Step(
        ref=change.ref,
        namespace=change.namespace,
        at=change.at,
        since=change.since,
        title=change.title,
        how=how(change, details, alone),
        details=details,
        by=change.by,
        via=change.via,
    )
    return _Candidate(step, fits, _direct(found, incident, pods))


def _from_audit(audit: AuditEvent, incident: Incident, since: Since) -> _Candidate | None:
    """A change KubeiQ made to something the journal does not follow, such as a Secret."""
    ref = audited_ref(audit)
    if ref is None:
        return None
    kind, name = ref.split("/")[0], ref.split("/")[-1]
    own = ref == incident.workload
    cause = f"{incident.root.cause or ''} {incident.root.summary}"
    same_namespace = ref.count("/") < 2 or ref.split("/")[1] == _namespace(incident.workload)
    named = same_namespace and f"{kind.lower()} {name.lower()}" in " ".join(
        cause.lower().replace("'", "").replace('"', "").split()
    )
    pod = kind == "Pod" and any(
        ref.startswith(f"Pod/{w.namespace}/{w.name}-") for w in since.target.workloads
    )
    if not (own or named or pod or ref in since.target.refs):
        return None
    what = f"{kind} {name}"
    doing, done = _DOING.get(audit.action, ("editing {}", "{} was edited"))
    extra = f" {audit.detail}" if audit.action == "k8s.scale" and audit.detail else ""
    if audit.action == FIX and audit.detail:
        # "Set the target port to 8080 (now 80)": what it is now called "now" was then.
        said = tidy(audit.detail).rsplit(" (now ", 1)[0][:160]
        extra = f" ({said[:1].lower()}{said[1:]})"
    at = aware(audit.created_at)
    step = Step(
        ref=ref,
        namespace=audit.namespace,
        at=at,
        title=redact(done.format(what) + extra),
        how=redact(doing.format(what) + extra),
        by=audit.username,
    )
    ends = audit.action not in {"k8s.restart", "k8s.suspend"} and not (
        audit.action == "k8s.delete" and (own or pod)
    )
    return _Candidate(step, ends and (own or named) and kind not in _JOURNALED, own or named)


def _namespace(ref: str) -> str | None:
    parts = ref.split("/")
    return parts[1] if len(parts) == 3 else None


# --- the verdict ---------------------------------------------------------------------------


def _gone(incident: Incident, bundle: EvidenceBundle) -> str | None:
    """Why there is nothing left to be broken, if that is so."""
    kind, name = incident.workload.split("/")[0], incident.workload.split("/")[-1]
    groups: dict[str, tuple[str, set[str]]] = {
        "Deployment": ("workloads", {w.ref for w in bundle.workloads}),
        "StatefulSet": ("workloads", {w.ref for w in bundle.workloads}),
        "DaemonSet": ("workloads", {w.ref for w in bundle.workloads}),
        "Pod": ("pods", {p.ref for p in bundle.pods}),
        "Service": ("services", {s.ref for s in bundle.services}),
        "Node": ("nodes", {n.ref for n in bundle.nodes}),
        "Job": ("jobs", {j.ref for j in bundle.jobs}),
    }
    if kind not in groups:
        return None
    collector, refs = groups[kind]
    unread = {g.collector for g in bundle.gaps}
    if incident.workload not in refs:
        return (
            None if collector in unread or "resources" in unread else f"{kind} {name} was removed"
        )
    workload = next((w for w in bundle.workloads if w.ref == incident.workload), None)
    if workload and workload.desired == 0 and kind != "DaemonSet":
        return f"{kind} {name} was scaled to 0"
    return None


def _over_before(
    step: Step, incident: Incident, bundle: EvidenceBundle, last_seen: datetime
) -> bool:
    """Something shows that it worked again before the change was made."""
    workload = next((w for w in bundle.workloads if w.ref == incident.workload), None)
    available = next(
        (c for c in (workload.conditions if workload else []) if c.type == "Available"), None
    )
    since = available.since if available and available.status == "True" else None
    return since is not None and last_seen < since < step.at - SLACK


def resolve(
    incident: Incident,
    since: Since | None,
    bundle: EvidenceBundle | None,
    start: datetime,
    last_seen: datetime,
    end: datetime,
    interval: timedelta,
) -> Resolution:
    """``last_seen``: the last scan that found it. ``end``: the first that did not."""
    if since is None or bundle is None:
        return Resolution("unknown", [])
    pods = _pods(since, incident, bundle)
    ignored = _undone(since.audits, start)
    found = [
        c
        for f in since.changes
        if f.change.at <= end + SLACK and f.change.at >= end - WINDOW
        if (c := _from_change(f, incident, since, pods, ignored))
    ]
    for audit in since.audits:
        at = aware(audit.created_at)
        if audit.id in ignored or not _changes_cluster(audit):
            continue
        if not max(start, end - WINDOW) <= at <= end + SLACK:
            continue
        ref = audited_ref(audit)
        if any(c.step.ref == ref and abs(c.step.at - at) <= SLACK for c in found):
            continue  # the journal has it, with what it changed
        if candidate := _from_audit(audit, incident, since):
            found.append(candidate)
    found.sort(key=lambda c: c.step.at, reverse=True)
    steps = [c.step for c in found]
    if reason := _gone(incident, bundle):
        return Resolution("removed", [_ended(incident, reason, steps, last_seen, end)])

    could = [c for c in found if c.fits]
    main = next((c.step for c in could if c.direct), None)
    if (
        main is not None
        # Known only to be somewhere between two scans, the last of which no longer saw the
        # problem: it may have been over before.
        and (main.since is None or main.at <= last_seen)
        # Still seen long after it: it was not that.
        and last_seen - main.at <= max(SETTLE, interval)
        and not any(
            c.step is not main and abs(main.at - c.step.at) < max(SETTLE, interval) for c in could
        )
        and not _over_before(main, incident, bundle, last_seen)
    ):
        main.fixed_it = True
        steps = [main, *(s for s in steps if s is not main)]
        return Resolution("fixed", steps[:MAX_STEPS])
    return Resolution("changed" if steps else "unknown", steps[:MAX_STEPS])


def _ended(
    incident: Incident, reason: str, steps: list[Step], last_seen: datetime, end: datetime
) -> Step:
    """The end of the workload itself, with who did it when KubeiQ knows."""
    who = next((s for s in steps if s.ref == incident.workload and s.by), None)
    return Step(
        ref=incident.workload,
        namespace=_namespace(incident.workload),
        at=who.at if who else end,
        since=None if who else last_seen,
        title=reason,
        how=reason,
        by=who.by if who else None,
    )
