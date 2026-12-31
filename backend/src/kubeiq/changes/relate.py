"""Which changes belong to an incident, in what order, and what may be said about them.

A change is listed when it came before the incident started and touches something the failing
workload uses. "Broke 4 minutes after ..." is said only when more than the clock supports it:
the change can cause this kind of problem, the failing pods run or read what changed, and the
workload was healthy before. Even then it is a fact about time, not a verdict on the cause.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta

from kubeiq.changes import spec
from kubeiq.changes.cluster import Found, revision_of
from kubeiq.changes.models import Change
from kubeiq.collectors.models import EvidenceBundle, PodSnapshot, WorkloadSnapshot
from kubeiq.detectors.helpers import workload_of
from kubeiq.detectors.models import Incident

WINDOW = timedelta(hours=24)  # older changes are not "just before"
CLAIM_WINDOW = timedelta(hours=1)
MAX_CHANGES = 5
# API times are whole seconds, and a pod can fail in the second it was created.
_SLACK = timedelta(seconds=2)

# The kinds of problem that only some changes can cause. Anything not listed (a crash, a failed
# probe, a stuck rollout) can follow from any change to the pods.
_FITS: dict[str, set[str]] = {
    "ImagePullBackOff": {"image", "pull", "account"},
    "FailedScheduling": {"resources", "replicas", "placement", "volumes", "node"},
    "PodCreateFailed": {"resources", "replicas", "account", "other"},
    "CreateContainerConfigError": {"env", "config"},
    "VolumeMountFailed": {"volumes", "config"},
    "VolumeClaimPending": {"volumes"},
    "SelectorMismatch": {"labels", "replicas"},
    "ScaledToZero": {"replicas"},
    "NoReadyEndpoints": {"labels", "replicas", "image", "env", "config", "probe", "command"},
    "NodeNotReady": {"node"},
    "Evicted": {"node", "resources", "placement"},
}
_NOT_A_CRASH = {"replicas", "node", "labels"}


@dataclass
class Start:
    """When an incident started. ``exact``: seen in the evidence, not just bounded by it."""

    at: datetime
    exact: bool


@dataclass
class History:
    """What Watch knows about the workload."""

    since: datetime | None = None  # scanned from then on
    open_since: datetime | None = None  # the open incident for the same problem
    failing: list[tuple[datetime, datetime | None]] | None = None  # earlier incidents


def failing_pods(incident: Incident, bundle: EvidenceBundle) -> list[PodSnapshot]:
    affected = set(incident.affected)
    return [
        p
        for p in bundle.pods
        if p.unhealthy and (p.ref in affected or workload_of(p) == incident.workload)
    ]


def started(incident: Incident, bundle: EvidenceBundle, history: History) -> Start | None:
    pods = failing_pods(incident, bundle)
    refs = {incident.workload, *incident.affected, *(p.ref for p in pods)}
    kind, _, rest = incident.workload.partition("/")
    replicasets = f"ReplicaSet/{rest}-" if kind == "Deployment" else None
    signs: list[datetime] = []
    for event in bundle.events:
        mine = event.involved in refs or (replicasets and event.involved.startswith(replicasets))
        # A probe also fails while a healthy pod starts, so it does not date the failure.
        if mine and event.reason != "Unhealthy" and event.first_seen:
            signs.append(event.first_seen)
    for pod in pods:
        restarts = sum(c.restart_count for c in pod.containers)
        if restarts == 0:
            signs += [
                c.since
                for c in pod.conditions
                if c.type == "Ready" and c.status != "True" and c.since
            ]
        signs += [
            c.last_finished_at
            for c in pod.containers
            if c.restart_count == 1 and c.last_finished_at
        ]
    known = history.open_since
    if signs:
        first = min(signs)
        if known and known < first - timedelta(minutes=1):
            return Start(known, exact=False)  # the pods were replaced since it started
        return Start(first, exact=True)
    created = [p.created_at for p in pods if p.created_at]
    bounds = [t for t in (known, min(created, default=None)) if t]
    return Start(min(bounds), exact=False) if bounds else None


def healthy_before(
    workload: WorkloadSnapshot | None,
    bundle: EvidenceBundle,
    at: datetime,
    history: History,
    created: datetime | None,
) -> bool:
    """Something shows that the workload worked when the change was made."""
    if created and created >= at - timedelta(seconds=1):
        return False
    for start, end in history.failing or []:
        if start <= at and (end is None or end > at):
            return False
    watched = history.since is not None and history.since < at
    if workload is None:
        return watched
    available = next((c for c in workload.conditions if c.type == "Available" and c.since), None)
    if available and available.since:
        if available.status == "True":
            return available.since <= at or watched
        return available.since >= at - _SLACK
    older = any(
        workload_of(p) == workload.ref
        and not p.unhealthy
        and p.phase == "Running"
        and p.created_at is not None
        and p.created_at <= at
        for p in bundle.pods
    )
    return older or watched


def fits(incident: Incident, found: Found) -> bool:
    allowed = _FITS.get(incident.root.type)
    if allowed is None:
        return bool(found.parts - _NOT_A_CRASH)
    return bool(found.parts & allowed) or found.change.kind == "restart"


def touches(incident: Incident, bundle: EvidenceBundle, found: Found) -> tuple[bool, str | None]:
    """Whether the failing pods run or read what changed, and that in words. The second value
    is None when the change cannot have reached them at all."""
    change = found.change
    pods = failing_pods(incident, bundle)
    if change.kind in {"rollout", "restart"}:
        if not pods or found.revision is None:
            return False, "The workload was changed"
        if any(revision_of(p) == found.revision for p in pods):
            return True, "The failing pods run this version"
        if any(revision_of(p) == found.replaced for p in pods):
            return False, None  # they run the version from before it
        return False, "The failing pods run another version"
    if change.kind == "config":
        if not found.mounted and pods and not any(_started_after(p, change) for p in pods):
            return False, None  # read at start, and nothing has started since
        return bool(
            pods
        ), "The failing pods read this ConfigMap" if pods else "It reads this ConfigMap"
    if change.kind == "scale":
        return True, None if change.ref == incident.workload else "It runs the pods of this Service"
    name = change.ref.split("/", 1)[1]
    if change.ref == incident.workload:
        return True, None
    if pods and all(p.node == name for p in pods):
        return True, "The failing pods run on this node"
    if incident.root.type == "FailedScheduling":
        return change.details[0].what != "joined the cluster", "It changes where pods can run"
    moved = change.details[0].what == "left the cluster" and any(
        p.created_at and timedelta(0) <= p.created_at - change.at <= timedelta(minutes=10)
        for p in pods
    )
    return False, "The pods were created again after it" if moved else ""


def _started_after(pod: PodSnapshot, change: Change) -> bool:
    since = change.since or change.at
    times = [pod.created_at] + [
        t for c in pod.containers for t in (c.started_at, c.last_started_at)
    ]
    return any(t is not None and t >= since - _SLACK for t in times) or any(
        c.state == "waiting" for c in pod.containers
    )


def gap_text(seconds: int) -> str:
    if seconds < 60:
        return "less than a minute"
    for size, word in ((86400, "day"), (3600, "hour"), (60, "minute")):
        if seconds >= size:
            count = seconds // size
            return f"{count} {word}{'' if count == 1 else 's'}"
    raise AssertionError


def _score(incident: Incident, found: Found, fit: bool, direct: bool, gap: timedelta) -> int:
    change = found.change
    base = {"rollout": 100, "config": 90, "scale": 70, "node": 60, "restart": 40}[change.kind]
    if not fit:
        base -= 50
    if not direct:
        base -= 40
    for limit, cost in ((timedelta(minutes=10), 0), (CLAIM_WINDOW, 5), (timedelta(hours=6), 20)):
        if gap <= limit:
            base -= cost
            break
    else:
        base -= 35
    # The diagnosis itself names what changed: the variable, the ConfigMap, the key.
    root = incident.root
    said = " ".join([root.cause or "", root.summary, str(root.details.get("log_line") or "")])
    names = [
        d.what.removeprefix("Key ").split(" in ")[0]
        for d in change.details
        if d.part in {"env", "config"}
    ]
    if change.kind == "config":
        names.append(change.ref.split("/")[-1])
    if any(name and name in said for name in names):
        base += 20
    return base


def relate(
    incident: Incident,
    bundle: EvidenceBundle,
    workload: WorkloadSnapshot | None,
    candidates: list[Found],
    history: History,
    created: datetime | None,
) -> list[Change]:
    """The changes before this incident started, most likely first."""
    start = started(incident, bundle, history)
    until = start.at if start else bundle.collected_at
    ranked = []
    for found in candidates:
        change = found.change
        earliest = change.since or change.at
        if earliest > until + _SLACK or change.at < until - WINDOW:
            continue
        if created and change.at <= created and change.kind != "node":
            continue  # it was made like this
        direct, relation = touches(incident, bundle, found)
        if relation is None and change.kind in {"config", "rollout", "restart"}:
            continue
        fit = fits(incident, found)
        if change.kind == "node" and not (relation or direct):
            continue  # some node, somewhere: nothing ties it to this
        gap = max(timedelta(0), until - change.at)
        change.title = spec.title(change)
        change.relation = relation or None
        if start and change.since is None:
            change.gap_seconds = int(gap.total_seconds())
        claim = (
            start is not None
            and start.exact
            and change.since is None
            and fit
            and direct
            and gap <= CLAIM_WINDOW
            and healthy_before(workload, bundle, change.at, history, created)
        )
        if claim:
            seconds = int(gap.total_seconds())
            change.headline = f"Broke {gap_text(seconds)} after {spec.clause(change)}"
        ranked.append((_score(incident, found, fit, direct, gap), change))
    ranked.sort(key=lambda r: (-r[0], -r[1].at.timestamp()))
    changes = [change for _, change in ranked[:MAX_CHANGES]]
    for change in changes[1:]:
        change.headline = None  # one statement per incident; the rest are listed with their times
    return changes
