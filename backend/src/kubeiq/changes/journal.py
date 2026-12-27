"""The change journal: what each object looked like at the last scan, and what differed since.

Fed by Watch's own scans, so it costs one more list per scan (ConfigMaps, metadata only) plus a
read of each ConfigMap that changed. An object is compared only when its generation (workloads)
or resourceVersion (ConfigMaps) moved, so status updates cost nothing and never count.
"""

import asyncio
from collections import Counter
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from shlex import quote
from typing import Any

from kubernetes.client import ApiClient
from kubernetes.client.exceptions import ApiException
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from kubeiq.changes import cluster, spec
from kubeiq.changes.cluster import Found
from kubeiq.changes.models import Change, ChangeDetail
from kubeiq.collectors.models import EvidenceBundle, WorkloadSnapshot, make_ref
from kubeiq.core.k8s import METADATA_LIST, get_json
from kubeiq.db.models import DEFAULT_ORG, ChangeEntry, ChangeState
from kubeiq.settings.crypto import fingerprint

MAX_OBJECTS = 3000  # per cluster
MAX_READS = 50  # ConfigMaps read per scan; the rest wait for the next one
MAX_ENTRIES = 2000  # per cluster
MAX_PER_OBJECT = 20  # an object that changes all day must not push the others out
MAX_KEYS = 500
PAGE = 500
CLUSTER = ""  # the ref of the cluster's own row
_CHUNK = 400  # refs per query


@dataclass
class Seen:
    """An object at this scan. ``data`` is worked out only when its version moved."""

    version: str
    raw: Any = None


@dataclass
class Round:
    """What one scan found, before it is written down."""

    states: dict[str, tuple[str, dict[str, Any]]] = field(default_factory=dict)
    gone: list[str] = field(default_factory=list)
    entries: list[Found] = field(default_factory=list)


def to_dict(api: ApiClient, raw: Any) -> dict[str, Any]:
    """A typed client object as the JSON the API speaks."""
    if isinstance(raw, dict):
        return raw
    result: dict[str, Any] = api.sanitize_for_serialization(raw)
    return result


def _workload_version(workload: WorkloadSnapshot) -> str:
    meta = workload.raw["metadata"] if isinstance(workload.raw, dict) else workload.raw.metadata
    if isinstance(meta, dict):
        return f"{meta.get('uid')}:{meta.get('generation')}"
    return f"{meta.uid}:{meta.generation}"


def _config_versions(api: ApiClient) -> dict[str, str]:
    """Version per ConfigMap ref, from a metadata-only list: no values are transferred."""
    found: dict[str, str] = {}
    token = ""
    while True:
        query = [("limit", str(PAGE))] + ([("continue", token)] if token else [])
        page = get_json(api, "/api/v1/configmaps", query, METADATA_LIST)
        for item in page.get("items") or []:
            meta = item["metadata"]
            ref = make_ref("ConfigMap", meta["namespace"], meta["name"])
            found[ref] = f"{meta.get('uid')}:{meta.get('resourceVersion')}"
        token = (page.get("metadata") or {}).get("continue") or ""
        if not token:
            return found


def look(
    api: ApiClient, bundle: EvidenceBundle, known: dict[str, str]
) -> tuple[dict[str, Seen], set[str]]:
    """Every object the journal follows, and the kinds that could not be read. ``known`` holds
    the versions of the last scan: a workload that did not move is not converted again."""
    gaps = {g.collector for g in bundle.gaps}
    blind = {kind for kind, name in (("workload", "workloads"), ("Node", "nodes")) if name in gaps}
    seen: dict[str, Seen] = {}
    for node in bundle.nodes:
        seen[node.ref] = Seen(f"{node.uid}:{node.unschedulable}", node)
    if not bundle.nodes:
        blind.add("Node")
    used: set[str] = set()
    for workload in bundle.workloads:
        if workload.raw is None:
            continue
        seen[workload.ref] = Seen(_workload_version(workload), workload.raw)
        pod_spec = _pod_spec(api, workload.raw)
        used |= {make_ref("ConfigMap", workload.namespace, n) for n in spec.config_names(pod_spec)}
    try:
        versions = _config_versions(api)
    except ApiException:
        blind.add("ConfigMap")
        versions = {}
    for ref in sorted(used & versions.keys()):
        seen[ref] = Seen(versions[ref])
    # A ConfigMap still in use that is no longer there was deleted; an unused one is forgotten.
    seen.update({ref: Seen("deleted") for ref in used & known.keys() - versions.keys()})
    if "ConfigMap" in blind:
        seen = {ref: s for ref, s in seen.items() if not ref.startswith("ConfigMap/")}
    return dict(list(seen.items())[:MAX_OBJECTS]), blind


def _pod_spec(api: ApiClient, raw: Any) -> dict[str, Any]:
    template = raw["spec"]["template"] if isinstance(raw, dict) else raw.spec.template
    return dict(to_dict(api, template).get("spec") or {})


def compare(
    api: ApiClient,
    bundle: EvidenceBundle,
    seen: dict[str, Seen],
    blind: set[str],
    known: dict[str, tuple[str, dict[str, Any]]],
    versions: dict[str, str],
    since: datetime | None,
) -> Round:
    """``known``: version and data of the objects whose version moved. ``versions``: of all.
    Without ``since`` this is the first scan of the cluster: a baseline, nothing changed."""
    done, now, reads = Round(), bundle.collected_at, 0
    data: dict[str, Any]
    for ref, item in seen.items():
        if versions.get(ref) == item.version:
            continue
        kind, _, rest = ref.partition("/")
        before = known.get(ref, ("", None))[1]
        if kind == "Node":
            data = {"cordoned": item.version.endswith(":True")}
            found = _node(ref, item.raw, before, data, since, now)
        elif kind == "ConfigMap":
            if item.version == "deleted":
                data, found = {"keys": {}}, _deleted(ref, before, since, now)
            else:
                if reads >= MAX_READS:
                    continue
                reads += 1
                namespace, _, name = rest.partition("/")
                try:
                    cm = get_json(api, f"/api/v1/namespaces/{namespace}/configmaps/{name}")
                except ApiException:
                    continue  # tried again at the next scan
                values = cluster.config_values(cm)
                data = {"keys": dict(list(values.items())[:MAX_KEYS])}
                found = _config(ref, cm, before, data, since, now)
        else:
            workload = to_dict(api, item.raw)
            data = _workload_data(workload)
            found = _workload(ref, workload, before, data, since, now, autoscaled(bundle, ref))
        done.states[ref] = (item.version, data)
        if since is not None:
            done.entries.extend(found)
    for ref in versions.keys() - seen.keys() - {CLUSTER}:
        kind = ref.split("/", 1)[0]
        group = kind if kind in {"Node", "ConfigMap"} else "workload"
        if group in blind or len(seen) >= MAX_OBJECTS:
            continue
        done.gone.append(ref)
        if kind == "Node" and since is not None:
            name = ref.split("/", 1)[1]
            done.entries.append(Found(cluster.node_change(name, "left the cluster", now, since)))
    return done


def autoscaled(bundle: EvidenceBundle, ref: str) -> bool:
    """An autoscaler sets the replicas, so they move all day. When the autoscalers could not be
    read, assume there is one: no scale change is better than a wrong one."""
    if any(g.collector in {"horizontalpodautoscalers", "resources"} for g in bundle.gaps):
        return True
    return any(a.target == ref for a in bundle.autoscalers)


def _workload_data(workload: dict[str, Any]) -> dict[str, Any]:
    body = workload.get("spec") or {}
    return {"spec": spec.flatten(body.get("template") or {}), "replicas": body.get("replicas")}


def _when(
    written: datetime | None, since: datetime | None, now: datetime
) -> tuple[datetime, datetime | None]:
    """The write time when it falls in this interval, else "between the two scans"."""
    if written and since and since - timedelta(seconds=5) <= written <= now + timedelta(minutes=1):
        return written, None
    return now, since


def _workload(
    ref: str,
    workload: dict[str, Any],
    before: dict[str, Any] | None,
    data: dict[str, Any],
    since: datetime | None,
    now: datetime,
    scaler: bool,
) -> list[Found]:
    if not before:
        return []  # new: it has no earlier state to differ from
    found = []
    kind, namespace, name = ref.split("/")
    details = spec.diff(before.get("spec") or {}, data["spec"])
    real = [d for d in details if d.part != "restart"]
    if details:
        written, manager = cluster.last_write(workload["metadata"], "spec", "template")
        at, lower = _when(written, since, now)
        change = Change(
            kind="rollout" if real else "restart",
            ref=ref,
            namespace=namespace,
            at=at,
            since=lower,
            title="",
            details=real,
            rollback=_set_images(kind, namespace, name, real),
        )
        found.append(Found(change, manager))
    old, new = before.get("replicas"), data["replicas"]
    if old != new and new is not None and not scaler:
        at, lower = _when(None, since, now)
        found.append(
            Found(cluster.scale_change(ref, None if old is None else str(old), str(new), at, lower))
        )
    return found


def _set_images(kind: str, namespace: str, name: str, details: list[ChangeDetail]) -> list[str]:
    """Undo without a revision to go back to: possible when only images changed. Kubernetes
    takes almost any text as an image name, and people paste this into a shell."""
    pairs = []
    for detail in details:
        if detail.part != "image" or detail.action != "changed" or not detail.before:
            return []
        pairs.append(f"{detail.what.removeprefix('Image of ')}={quote(detail.before)}")
    target = f"{kind.lower()}/{name}"
    return [f"kubectl set image {target} {' '.join(pairs)} -n {namespace}"] if pairs else []


def _config(
    ref: str,
    cm: dict[str, Any],
    before: dict[str, Any] | None,
    data: dict[str, Any],
    since: datetime | None,
    now: datetime,
) -> list[Found]:
    old = (before or {}).get("keys")
    if old is None:
        return []
    details = cluster.config_details(old, data["keys"])
    if not details:
        return []  # labels, annotations or a write that set the same values
    writes = [cluster.last_write(cm["metadata"], part) for part in ("data", "binaryData")]
    written, manager = max(writes, key=lambda w: w[0].timestamp() if w[0] else 0.0)
    at, lower = _when(written, since, now)
    change = Change(
        kind="config",
        ref=ref,
        namespace=ref.split("/")[1],
        at=at,
        since=lower,
        title="",
        details=details,
    )
    return [Found(change, manager, before=old)]


def _deleted(
    ref: str, before: dict[str, Any] | None, since: datetime | None, now: datetime
) -> list[Found]:
    if not before:
        return []
    details = [ChangeDetail(part="config", what="ConfigMap", action="removed")]
    change = Change(
        kind="config",
        ref=ref,
        namespace=ref.split("/")[1],
        at=now,
        since=since,
        title="",
        details=details,
    )
    return [Found(change)]


def _node(
    ref: str,
    node: Any,
    before: dict[str, Any] | None,
    data: dict[str, Any],
    since: datetime | None,
    now: datetime,
) -> list[Found]:
    name = ref.split("/", 1)[1]
    if before is None:
        at, lower = _when(node.created_at, since, now)
        return [Found(cluster.node_change(name, "joined the cluster", at, lower))]
    if before.get("cordoned") == data["cordoned"]:
        return []
    if data["cordoned"]:
        undo = f"kubectl uncordon {name}"
        return [Found(cluster.node_change(name, "was cordoned", now, since, undo))]
    return [Found(cluster.node_change(name, "was uncordoned", now, since))]


# --- the database side ---------------------------------------------------------------------


def aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=UTC)  # SQLite drops the zone


async def record(session: AsyncSession, api: ApiClient, bundle: EvidenceBundle) -> int:
    """Compare a scan of the whole cluster with the last one and write down what differs."""
    cluster_id = bundle.scope.cluster_id
    key = fingerprint("journal")
    marker = await session.get(ChangeState, (DEFAULT_ORG, cluster_id, CLUSTER))
    if marker and marker.version != key:
        # The encryption key changed: old fingerprints say nothing. Start over from here.
        await session.execute(delete(ChangeState).where(ChangeState.cluster_id == cluster_id))
        session.expunge(marker)
        marker = None
    since = aware(marker.seen_at) if marker else None
    versions: dict[str, str] = {
        ref: version
        for ref, version in (
            await session.execute(
                select(ChangeState.ref, ChangeState.version).where(
                    ChangeState.org_id == DEFAULT_ORG,
                    ChangeState.cluster_id == cluster_id,
                    ChangeState.ref != CLUSTER,
                )
            )
        ).all()
    }
    seen, blind = await asyncio.to_thread(look, api, bundle, versions)
    moved = [ref for ref, item in seen.items() if versions.get(ref, item.version) != item.version]
    rows: dict[str, ChangeState] = {}
    for start in range(0, len(moved), _CHUNK):
        part = await session.scalars(
            select(ChangeState).where(
                ChangeState.org_id == DEFAULT_ORG,
                ChangeState.cluster_id == cluster_id,
                ChangeState.ref.in_(moved[start : start + _CHUNK]),
            )
        )
        rows |= {row.ref: row for row in part.all()}
    known = {ref: (row.version, row.data) for ref, row in rows.items()}
    done = await asyncio.to_thread(compare, api, bundle, seen, blind, known, versions, since)

    now = bundle.collected_at
    for ref, (version, data) in done.states.items():
        if row := rows.get(ref):
            row.version, row.data, row.seen_at = version, data, now
        else:
            session.add(
                ChangeState(
                    cluster_id=cluster_id,
                    ref=ref,
                    version=version,
                    data=data,
                    first_seen=now,
                    seen_at=now,
                )
            )
    for start in range(0, len(done.gone), _CHUNK):
        await session.execute(
            delete(ChangeState).where(
                ChangeState.org_id == DEFAULT_ORG,
                ChangeState.cluster_id == cluster_id,
                ChangeState.ref.in_(done.gone[start : start + _CHUNK]),
            )
        )
    for found in done.entries[:MAX_ENTRIES]:
        found.change.title = spec.title(found.change)
        session.add(
            ChangeEntry(
                cluster_id=cluster_id,
                namespace=found.change.namespace,
                ref=found.change.ref,
                at=found.change.at,
                data={
                    "change": found.change.model_dump(mode="json"),
                    "manager": found.manager,
                    "before": found.before,
                },
            )
        )
    if marker:
        marker.seen_at = now
    else:
        session.add(
            ChangeState(
                cluster_id=cluster_id,
                ref=CLUSTER,
                version=key,
                data={},
                first_seen=now,
                seen_at=now,
            )
        )
    await session.commit()
    if done.entries:
        await _trim(session, cluster_id)
    return len(done.entries)


async def _trim(session: AsyncSession, cluster_id: str) -> None:
    """Keep the newest entries, per cluster and per object."""
    rows = await session.execute(
        select(ChangeEntry.id, ChangeEntry.ref)
        .where(ChangeEntry.org_id == DEFAULT_ORG, ChangeEntry.cluster_id == cluster_id)
        .order_by(ChangeEntry.at.desc(), ChangeEntry.id.desc())
    )
    per_object: Counter[str] = Counter()
    drop, kept = [], 0
    for entry_id, ref in rows.all():
        per_object[ref] += 1
        if kept >= MAX_ENTRIES or per_object[ref] > MAX_PER_OBJECT:
            drop.append(entry_id)
        else:
            kept += 1
    for start in range(0, len(drop), _CHUNK):
        part = drop[start : start + _CHUNK]
        await session.execute(delete(ChangeEntry).where(ChangeEntry.id.in_(part)))
    await session.commit()


async def prune(session: AsyncSession, clusters: set[str], days: int, now: datetime) -> None:
    """Drop what is older than ``days``, and clusters that are no longer watched. With 0 days
    the journal is off and keeps nothing."""
    keep = clusters if days > 0 else set()
    for table in (ChangeState, ChangeEntry):
        have = await session.scalars(select(table.cluster_id).distinct())
        for cluster_id in set(have.all()) - keep:
            await session.execute(delete(table).where(table.cluster_id == cluster_id))
    await session.execute(delete(ChangeEntry).where(ChangeEntry.at < now - timedelta(days=days)))
    await session.commit()


async def entries(session: AsyncSession, cluster_id: str, after: datetime) -> list[Found]:
    rows = await session.scalars(
        select(ChangeEntry)
        .where(
            ChangeEntry.org_id == DEFAULT_ORG,
            ChangeEntry.cluster_id == cluster_id,
            ChangeEntry.at >= after,
        )
        .order_by(ChangeEntry.at.desc())
        .limit(MAX_ENTRIES)
    )
    return [
        Found(
            Change.model_validate(row.data["change"]),
            row.data.get("manager"),
            before=row.data.get("before"),
        )
        for row in rows.all()
    ]


async def states(session: AsyncSession, cluster_id: str, refs: set[str]) -> dict[str, ChangeState]:
    rows = await session.scalars(
        select(ChangeState).where(
            ChangeState.org_id == DEFAULT_ORG,
            ChangeState.cluster_id == cluster_id,
            ChangeState.ref.in_(sorted(refs)[:_CHUNK]),
        )
    )
    return {row.ref: row for row in rows.all()}
