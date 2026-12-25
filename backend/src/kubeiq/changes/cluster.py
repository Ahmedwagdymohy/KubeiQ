"""What the cluster itself still remembers: old revisions of a workload, when a ConfigMap was
last written, scale and node events. Works at once, with no history of our own.

Everything here is a plain read, runs in a thread and is about one incident.
"""

import json
import re
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from itertools import pairwise
from typing import Any

from kubernetes.client import ApiClient
from kubernetes.client.exceptions import ApiException

from kubeiq.changes import spec
from kubeiq.changes.models import Change, ChangeDetail
from kubeiq.clusters.kube import CLIENT_MANAGER, FIX_MANAGER
from kubeiq.collectors.models import PodSnapshot, make_ref
from kubeiq.core.k8s import get_json
from kubeiq.settings.crypto import fingerprint

MAX_REVISIONS = 6
MAX_CONFIGMAPS = 8
REVISION = "deployment.kubernetes.io/revision"
REUSED = "deployment.kubernetes.io/revision-history"
APPLIED = "kubectl.kubernetes.io/last-applied-configuration"
_SCALED = re.compile(r"Scaled (?:up|down) replica set (\S+) from (\d+) to (\d+)")
# A manager name says which tool wrote the object. Names of generic clients say nothing.
_TOOLS = (
    ("kubectl", "kubectl"),
    ("helm", "Helm"),
    ("argocd", "Argo CD"),
    ("kustomize-controller", "Flux"),
    ("terraform", "Terraform"),
    ("before-first-apply", None),
    (CLIENT_MANAGER, None),
    (FIX_MANAGER, "KubeiQ"),
)


def parse_time(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        return value
    return datetime.fromisoformat(value.replace("Z", "+00:00")) if value else None


def tool(manager: str | None) -> str | None:
    for prefix, name in _TOOLS:
        if (manager or "").lower().startswith(prefix.lower()):
            return name
    return manager or None


@dataclass
class Found:
    """A change with what is needed to relate and undo it, but not to show it."""

    change: Change
    manager: str | None = None
    # Hashes of the revision a rollout created and of the one it replaced, as pods carry them.
    revision: str | None = None
    replaced: str | None = None
    applied: dict[str, str] | None = None  # fingerprints of a ConfigMap's last applied values
    before: dict[str, str] | None = None  # fingerprints of the values before the change
    mounted: bool = False  # a ConfigMap read as files
    parts: set[str] = field(default_factory=set)

    def copy(self) -> "Found":
        return replace(self, change=self.change.model_copy(deep=True))

    def __post_init__(self) -> None:
        fallback = "restart" if self.change.kind == "restart" else "config"
        self.parts = {d.part for d in self.change.details} or {fallback}


def last_write(meta: dict[str, Any], *path: str) -> tuple[datetime | None, str | None]:
    """When, and by which manager, any field under ``path`` was last written."""
    best: tuple[datetime | None, str | None] = (None, None)
    for entry in meta.get("managedFields") or []:
        node: Any = entry.get("fieldsV1") or {}
        for key in path:
            node = node.get(f"f:{key}") if isinstance(node, dict) else None
        at = parse_time(entry.get("time"))
        if node is not None and at and (best[0] is None or at >= best[0]):
            best = (at, entry.get("manager"))
    return best


@dataclass
class _Revision:
    number: int
    at: datetime | None  # None: used before, so its creation is not when it was last rolled out
    template: dict[str, Any]
    hash: str


def _owned(item: dict[str, Any], uid: str) -> bool:
    owners = (item.get("metadata") or {}).get("ownerReferences") or []
    return any(o.get("uid") == uid for o in owners)


def _revisions(api: ApiClient, workload: dict[str, Any], kind: str) -> list[_Revision]:
    """Oldest first. Deployments keep them as ReplicaSets, the others as ControllerRevisions."""
    meta = workload["metadata"]
    resource = "replicasets" if kind == "Deployment" else "controllerrevisions"
    labels = ((workload.get("spec") or {}).get("selector") or {}).get("matchLabels") or {}
    query = [("labelSelector", ",".join(f"{k}={v}" for k, v in sorted(labels.items())))]
    try:
        path = f"/apis/apps/v1/namespaces/{meta['namespace']}/{resource}"
        items = get_json(api, path, query if labels else None).get("items") or []
    except ApiException as exc:
        if exc.status == 403:  # connected with a role from before What Changed
            return []
        raise
    found = []
    for item in items:
        if not _owned(item, meta["uid"]):
            continue
        im = item["metadata"]
        notes, marks = im.get("annotations") or {}, im.get("labels") or {}
        if kind == "Deployment":
            number = int(notes.get(REVISION) or 0)
            template = (item.get("spec") or {}).get("template") or {}
            mark = marks.get("pod-template-hash", "")
        else:
            number = int(item.get("revision") or 0)
            template = ((item.get("data") or {}).get("spec") or {}).get("template") or {}
            # DaemonSet pods carry the hash, StatefulSet pods the name of the revision.
            mark = im["name"] if kind == "StatefulSet" else im["name"].rsplit("-", 1)[-1]
        at = None if REUSED in notes else parse_time(im.get("creationTimestamp"))
        found.append(_Revision(number, at, template, mark))
    found.sort(key=lambda r: r.number)
    for older, newer in pairwise(found):
        if older.at and newer.at and newer.at < older.at:
            newer.at = None  # created before the revision it replaced: it came back
    return found[-MAX_REVISIONS:]


def rollouts(
    api: ApiClient, workload: dict[str, Any], kind: str, unhealthy: list[PodSnapshot]
) -> list[Found]:
    meta = workload["metadata"]
    name, namespace = meta["name"], meta["namespace"]
    written, manager = last_write(meta, "spec", "template")
    revisions = _revisions(api, workload, kind)
    changes = []
    for index, (old, new) in enumerate(pairwise(revisions)):
        newest = index == len(revisions) - 2
        at = new.at or (written if newest else None)
        details = spec.diff(spec.flatten(old.template), spec.flatten(new.template))
        if at is None or not details:
            continue
        # Restarting is a change of its own only when nothing else changed with it.
        real = [d for d in details if d.part != "restart"]
        target = f"{kind.lower()}/{name}"
        undo = [f"kubectl rollout undo {target} -n {namespace} --to-revision={old.number}"]
        note = None
        if kind == "StatefulSet" and (
            stuck := [p.name for p in unhealthy if revision_of(p) == new.hash][:3]
        ):
            # The controller waits for a broken pod to become ready before it replaces it.
            undo.append(f"kubectl delete pod {' '.join(sorted(stuck))} -n {namespace}")
            note = "A StatefulSet does not replace a pod that never became ready, so it is deleted"
        change = Change(
            kind="rollout" if real else "restart",
            ref=make_ref(kind, namespace, name),
            namespace=namespace,
            at=at,
            title="",
            details=real,
            rollback=undo if real else [],
            rollback_note=note if real else None,
        )
        wrote = manager if newest else None
        changes.append(Found(change=change, manager=wrote, revision=new.hash, replaced=old.hash))
    return changes


def revision_of(pod: PodSnapshot) -> str | None:
    return pod.labels.get("pod-template-hash") or pod.labels.get("controller-revision-hash")


def config_values(configmap: dict[str, Any]) -> dict[str, str]:
    """Fingerprint per key. The values themselves are not kept."""
    values = {**(configmap.get("data") or {}), **(configmap.get("binaryData") or {})}
    return {key: fingerprint(value) for key, value in sorted(values.items())}


def config_details(before: dict[str, str], after: dict[str, str]) -> list[ChangeDetail]:
    details = []
    for key in sorted(before.keys() | after.keys()):
        if before.get(key) == after.get(key):
            continue
        detail = ChangeDetail(part="config", what=f"Key {key}")
        if key not in before or key not in after:
            detail.action = "removed" if key in before else "added"
        details.append(detail)
    return details[: spec.MAX_DETAILS]


def config_edit(
    api: ApiClient, namespace: str, name: str, mounted: bool, known: dict[str, str] | None
) -> Found | None:
    """The last edit of a ConfigMap. ``known``: the fingerprints the journal has of it."""
    try:
        cm = get_json(api, f"/api/v1/namespaces/{namespace}/configmaps/{name}")
    except ApiException as exc:
        if exc.status in {403, 404}:
            return None
        raise
    meta = cm["metadata"]
    now = config_values(cm)
    writes = [last_write(meta, part) for part in ("data", "binaryData")]
    at, manager = max(writes, key=lambda w: w[0].timestamp() if w[0] else 0.0)
    created = parse_time(meta.get("creationTimestamp"))
    if at is None or (created and at <= created):
        return None  # never written since it was created
    applied = _applied(meta)
    details = config_details(known, now) if known else []
    if not details and applied is not None:
        details = config_details(applied, now)
    if not details:
        keys = _written_keys(meta, at)
        if len(keys) == 1:  # a manager that owns one key can only have written that one
            details = [ChangeDetail(part="config", what=f"Key {keys[0]}")]
    change = Change(
        kind="config",
        ref=make_ref("ConfigMap", namespace, name),
        namespace=namespace,
        at=at,
        title="",
        details=details,
    )
    before = known if known and known != now else None
    restorable = applied if applied and applied != now and now.keys() <= applied.keys() else None
    return Found(change, manager, applied=restorable, before=before, mounted=mounted)


def _applied(meta: dict[str, Any]) -> dict[str, str] | None:
    """What ``kubectl apply`` last wrote. Differs from now after an edit or a patch."""
    text = (meta.get("annotations") or {}).get(APPLIED)
    try:
        return config_values(json.loads(text)) if text else None
    except (ValueError, AttributeError):
        return None


def _written_keys(meta: dict[str, Any], at: datetime) -> list[str]:
    for entry in meta.get("managedFields") or []:
        if parse_time(entry.get("time")) == at:
            data = (entry.get("fieldsV1") or {}).get("f:data") or {}
            if keys := [k[2:] for k in data if k.startswith("f:")]:
                return keys
    return []


def scales(api: ApiClient, workload: dict[str, Any]) -> list[Found]:
    """Scale events of a Deployment that are not part of a rollout."""
    meta = workload["metadata"]
    query = [("fieldSelector", f"involvedObject.uid={meta['uid']},reason=ScalingReplicaSet")]
    items = get_json(api, f"/api/v1/namespaces/{meta['namespace']}/events", query).get("items")
    seen: list[tuple[datetime, str, int, int]] = []
    for event in items or []:
        match = _SCALED.search(event.get("message") or "")
        at = parse_time(event.get("lastTimestamp") or event.get("eventTime"))
        if match and at:
            seen.append((at, match[1], int(match[2]), int(match[3])))
    seen.sort()
    changes = []
    for at, replicaset, before, after in seen:
        rolling = any(
            other != replicaset and abs(at - when) < timedelta(minutes=2)
            for when, other, _, _ in seen
        )
        # 0 to N is the ReplicaSet of a rollout starting, unless nothing else is moving and
        # it was scaled to zero before.
        first = before == 0 and not any(when < at and rs == replicaset for when, rs, _, _ in seen)
        if not rolling and not first:
            ref = make_ref("Deployment", meta["namespace"], meta["name"])
            changes.append(Found(scale_change(ref, str(before), str(after), at)))
    return changes


def scale_change(
    ref: str, before: str | None, after: str, at: datetime, since: datetime | None = None
) -> Change:
    kind, namespace, name = ref.split("/")
    return Change(
        kind="scale",
        ref=ref,
        namespace=namespace,
        at=at,
        since=since,
        title="",
        details=[ChangeDetail(part="replicas", what="Replicas", before=before, after=after)],
        rollback=[f"kubectl scale {kind.lower()}/{name} --replicas={before} -n {namespace}"]
        if before is not None
        else [],
    )


def node_change(
    name: str, what: str, at: datetime, since: datetime | None = None, undo: str | None = None
) -> Change:
    return Change(
        kind="node",
        ref=make_ref("Node", None, name),
        namespace=None,
        at=at,
        since=since,
        title="",
        details=[ChangeDetail(part="node", what=what)],
        rollback=[undo] if undo else [],
    )


def removed_nodes(api: ApiClient) -> list[Found]:
    """Nodes that left the cluster while events still remember it (an hour, usually)."""
    query = [("fieldSelector", "involvedObject.kind=Node,reason=RemovingNode")]
    found = []
    for event in get_json(api, "/api/v1/events", query).get("items") or []:
        at = parse_time(event.get("firstTimestamp") or event.get("eventTime"))
        name = (event.get("involvedObject") or {}).get("name")
        if at and name:
            found.append(Found(node_change(name, "left the cluster", at)))
    return found
