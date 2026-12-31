"""Finds the changes behind the incidents of one scan."""

import asyncio
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from kubernetes.client import ApiClient
from loguru import logger
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from kubeiq.changes import cluster, journal, relate, spec
from kubeiq.changes.cluster import Found
from kubeiq.changes.journal import aware
from kubeiq.changes.models import Change, problem
from kubeiq.clusters.kube import OUR_MANAGERS
from kubeiq.collectors.models import (
    EnvSource,
    EvidenceBundle,
    PodSnapshot,
    WorkloadSnapshot,
    make_ref,
)
from kubeiq.core.config import get_settings
from kubeiq.db.models import DEFAULT_ORG, AuditEvent, ChangeState, WatchIncident
from kubeiq.db.session import get_sessionmaker
from kubeiq.detectors.models import Incident
from kubeiq.git import service as git
from kubeiq.gitops import correlate
from kubeiq.gitops import service as gitops
from kubeiq.gitops.models import App, Owner

MAX_INCIDENTS = 30  # looked into per scan
PARALLEL = 4
TIMEOUT = 40.0
_KINDS = {"Deployment", "StatefulSet", "DaemonSet"}
_RESOURCES = {
    "deployments": "Deployment",
    "statefulsets": "StatefulSet",
    "daemonsets": "DaemonSet",
    "configmaps": "ConfigMap",
    "nodes": "Node",
}
_AUDITED = {
    "rollout": {"k8s.edit", "k8s.fix", "k8s.fix.undo"},
    "config": {"k8s.edit", "k8s.create", "k8s.delete"},
    "scale": {"k8s.scale", "k8s.edit"},
    "restart": {"k8s.restart"},
    "node": {"k8s.cordon", "k8s.uncordon", "k8s.drain", "k8s.delete", "k8s.edit"},
}


@dataclass
class Target:
    """What an incident depends on."""

    # The workload that fails, or the ones behind a Service that has no pods.
    workloads: list[WorkloadSnapshot]
    # (namespace, ConfigMap) -> read as files
    configs: dict[tuple[str, str], bool]

    @property
    def refs(self) -> set[str]:
        return {w.ref for w in self.workloads} | {
            make_ref("ConfigMap", namespace, name) for namespace, name in self.configs
        }


@dataclass
class Since:
    """What was done to the things an incident depends on, since it began."""

    target: Target
    changes: list[Found]
    audits: list[AuditEvent]  # every change made through KubeiQ to this cluster, newest first


class ChangeFinder:
    """``record``: also keep the journal (Watch, which sees the whole cluster on a schedule).
    ``known``: problems already looked into, by workload; they are not looked into again."""

    def __init__(
        self, cluster_id: str, record: bool = False, known: dict[str, str] | None = None
    ) -> None:
        self.cluster_id = cluster_id
        self.record = record
        self.known = known or {}
        # The last scan, for looking back once it is known what it no longer finds.
        self.api: ApiClient | None = None
        self.bundle: EvidenceBundle | None = None
        # The GitOps app behind each incident's workload, by incident id (ADR 0050).
        self.owners: dict[str, Owner] = {}

    async def find(
        self, api: ApiClient, bundle: EvidenceBundle, incidents: list[Incident]
    ) -> dict[str, list[Change]]:
        """Changes by incident id. An incident that could not be looked into is missing. Never
        raises: a diagnosis without its changes is still a diagnosis."""
        self.api, self.bundle = api, bundle
        try:
            return await asyncio.wait_for(self._find(api, bundle, incidents), TIMEOUT)
        except Exception as exc:
            logger.warning("What Changed failed for {}: {}", self.cluster_id, type(exc).__name__)
            return {}

    def for_model(self, incident: Incident, changes: list[Change]) -> list[Change]:
        """What a model may read. Watch's answers are shown to everyone who may read the
        incident's namespace, so they are not based on changes outside it."""
        if not self.record:
            return changes
        parts = incident.workload.split("/")
        namespace = parts[1] if len(parts) == 3 else None
        return [c for c in changes if namespace is None or c.namespace == namespace]

    async def since(self, incidents: list[tuple[Incident, datetime]]) -> dict[str, Since]:
        """For incidents the last scan no longer found: what changed after each one began. An
        incident that could not be looked into is missing. Never raises."""
        try:
            return await asyncio.wait_for(self._since(incidents[:MAX_INCIDENTS]), TIMEOUT)
        except Exception as exc:
            logger.warning("Looking back failed for {}: {}", self.cluster_id, type(exc).__name__)
            return {}

    async def _since(self, incidents: list[tuple[Incident, datetime]]) -> dict[str, Since]:
        api, bundle = self.api, self.bundle
        if api is None or bundle is None or not incidents:
            return {}
        targets = {i.id: _target(api, i, bundle) for i, _ in incidents}
        async with get_sessionmaker()() as session:
            memory = await _Memory.load(session, self.cluster_id, bundle, targets)
        joined = _joined(bundle)
        slots = asyncio.Semaphore(PARALLEL)

        async def one(incident: Incident, start: datetime) -> Since | None:
            target = targets[incident.id]
            async with slots:
                try:
                    found = await asyncio.to_thread(
                        _from_cluster, api, bundle, incident, target, memory
                    )
                except Exception as exc:
                    logger.debug("Looking back: {}: {}", incident.id, type(exc).__name__)
                    return None
            refs = target.refs | {incident.workload}
            old = [e for e in memory.entries if e.change.ref in refs or e.change.kind == "node"]
            changes = []
            for candidate in (e.copy() for e in merge([*found, *joined], old)):
                if (candidate.change.since or candidate.change.at) < start:
                    continue
                _finish(candidate, target, incident)
                candidate.change.title = spec.title(candidate.change)
                changes.append(candidate)
            return Since(target, changes, memory.audits)

        results = await asyncio.gather(*(one(i, start) for i, start in incidents))
        return {i.id: r for (i, _), r in zip(incidents, results, strict=True) if r is not None}

    async def _find(
        self, api: ApiClient, bundle: EvidenceBundle, incidents: list[Incident]
    ) -> dict[str, list[Change]]:
        if self.record and bundle.scope.namespace is None and get_settings().change_journal_days:
            try:
                async with get_sessionmaker()() as session:
                    await journal.record(session, api, bundle)
            except Exception:
                logger.exception("Change journal failed for {}", self.cluster_id)
        wanted = [i for i in incidents if self.known.get(i.workload) != problem(i.title)]
        wanted = wanted[:MAX_INCIDENTS]
        if not wanted:
            return {}
        targets = {i.id: _target(api, i, bundle) for i in wanted}
        # A scan of one namespace is shown to people who may read only that namespace.
        whole = bundle.scope.namespace is None
        async with get_sessionmaker()() as session:
            memory = await _Memory.load(session, self.cluster_id, bundle, targets)
        nodes: list[Found] = []
        if whole and any(i.root.type == "FailedScheduling" for i in wanted):
            nodes = await asyncio.to_thread(_quiet, cluster.removed_nodes, api)
        slots = asyncio.Semaphore(PARALLEL)

        async def one(incident: Incident) -> list[Change] | None:
            async with slots:
                try:
                    found = await asyncio.to_thread(
                        _from_cluster, api, bundle, incident, targets[incident.id], memory
                    )
                except Exception as exc:
                    logger.debug("What Changed: {} not read: {}", incident.id, type(exc).__name__)
                    return None
            target = targets[incident.id]
            refs = target.refs
            old = [e for e in memory.entries if e.change.ref in refs or e.change.kind == "node"]
            if whole:
                found = [*found, *nodes, *_joined(bundle)]
            else:
                old = [e for e in old if e.change.namespace == bundle.scope.namespace]
            workload = target.workloads[0] if target.workloads else None
            candidates = [e.copy() for e in merge(found, old)]
            for candidate in candidates:
                _finish(candidate, target, incident)
            changes = relate.relate(
                incident,
                bundle,
                workload,
                candidates,
                memory.history(incident),
                _created(api, workload),
            )
            for change in changes:
                memory.credit(change, candidates)
            return changes

        results = await asyncio.gather(*(one(i) for i in wanted))
        found = {i.id: r for i, r in zip(wanted, results, strict=True) if r is not None}
        await self._delivered(api, wanted, targets, found)
        return found

    async def _delivered(
        self,
        api: ApiClient,
        incidents: list[Incident],
        targets: dict[str, Target],
        found: dict[str, list[Change]],
    ) -> None:
        """Which GitOps app manages each failing workload, and which of its changes that app
        delivered. Never raises: a cluster without Argo CD or Flux has nothing to say here."""
        try:
            state = await gitops.state_of(self.cluster_id, api)
            if not state.apps:
                return
            delivered: list[tuple[App, list[Change]]] = []
            for incident in incidents:
                workloads = targets[incident.id].workloads
                if not workloads:
                    continue
                first = workloads[0]
                meta = journal.to_dict(api, first.raw)["metadata"]
                owner = gitops.owner_in(
                    state,
                    first.kind,
                    first.namespace,
                    first.name,
                    meta.get("labels") or {},
                    meta.get("annotations") or {},
                )
                # An app that is not believed about this workload is named only when it is in
                # the workload's own namespace: whoever reads the incident may read that app.
                owner = gitops.shown(owner, bool(owner and owner.namespace == first.namespace))
                app = gitops.app_of(state, owner) if owner else None
                if owner is None or app is None:
                    continue
                self.owners[incident.id] = owner
                managed = {r.ref for r in app.resources} | {first.ref}
                mine = [c for c in found.get(incident.id, []) if c.ref in managed]
                correlate.attach(app, mine)
                if owner.trusted and owner.verified:
                    delivered.append((app, [c for c in mine if c.source]))
            if any(changes for _, changes in delivered):
                left = git.MAX_LOOKUPS
                async with get_sessionmaker()() as session, asyncio.timeout(git.LOOKUP_SECONDS):
                    for app, changes in delivered:
                        left -= await git.enrich(session, self.cluster_id, app, changes, left)
        except TimeoutError:
            logger.debug("Git: commit lookups took too long for {}", self.cluster_id)
        except Exception as exc:
            logger.warning("GitOps state failed for {}: {}", self.cluster_id, type(exc).__name__)


def _quiet(fn: Any, *args: Any) -> list[Found]:
    try:
        return list(fn(*args))
    except Exception as exc:
        logger.debug("What Changed: {}: {}", fn.__name__, type(exc).__name__)
        return []


def _target(api: ApiClient, incident: Incident, bundle: EvidenceBundle) -> Target:
    workloads = _workloads(api, incident, bundle)
    configs: dict[tuple[str, str], bool] = {}
    for workload in workloads:
        body = _template(api, workload).get("spec") or {}
        for name, mounted in spec.config_names(body).items():
            configs[(workload.namespace, name)] = mounted
    if not workloads:  # a Job's pods, or a bare one
        for pod in relate.failing_pods(incident, bundle)[:3]:
            configs |= _pod_configs(pod)
    return Target(workloads, dict(list(configs.items())[: cluster.MAX_CONFIGMAPS]))


def _template(api: ApiClient, workload: WorkloadSnapshot) -> dict[str, Any]:
    return dict(journal.to_dict(api, workload.raw)["spec"].get("template") or {})


def _workloads(
    api: ApiClient, incident: Incident, bundle: EvidenceBundle
) -> list[WorkloadSnapshot]:
    if own := [w for w in bundle.workloads if w.ref == incident.workload and w.raw is not None]:
        return own
    service = next((s for s in bundle.services if s.ref == incident.workload), None)
    if service is None or not service.selector:
        return []
    behind = []
    for workload in bundle.workloads:
        if workload.namespace != service.namespace or workload.raw is None:
            continue
        labels = (_template(api, workload).get("metadata") or {}).get("labels") or {}
        if service.selector.items() <= labels.items():
            behind.append(workload)
    return behind[:3]


def _created(api: ApiClient, workload: WorkloadSnapshot | None) -> datetime | None:
    if workload is None:
        return None
    meta = journal.to_dict(api, workload.raw)["metadata"]
    return cluster.parse_time(meta.get("creationTimestamp"))


def _pod_configs(pod: PodSnapshot) -> dict[tuple[str, str], bool]:
    found: dict[tuple[str, str], bool] = {}
    for container in pod.containers:
        names = [e.split("/", 1)[1] for e in container.env_from if e.startswith("configMap/")]
        names += [
            (e.ref or "").split("/")[0] for e in container.env if e.source is EnvSource.CONFIG_MAP
        ]
        found |= {(pod.namespace, name): False for name in names}
    for volume in pod.volumes:
        if ": configMap/" in volume:
            found[(pod.namespace, volume.split(": configMap/", 1)[1])] = True
    return found


def _from_cluster(
    api: ApiClient,
    bundle: EvidenceBundle,
    incident: Incident,
    target: Target,
    memory: "_Memory",
) -> list[Found]:
    pods = relate.failing_pods(incident, bundle)
    found: list[Found] = []
    for workload in target.workloads:
        raw = journal.to_dict(api, workload.raw)
        found += cluster.rollouts(api, raw, workload.kind, pods)
        if workload.kind == "Deployment" and not journal.autoscaled(bundle, workload.ref):
            found += _quiet(cluster.scales, api, raw)
    for (namespace, name), mounted in target.configs.items():
        known = memory.keys(make_ref("ConfigMap", namespace, name))
        if edit := cluster.config_edit(api, namespace, name, mounted, known):
            found.append(edit)
    return found


def _joined(bundle: EvidenceBundle) -> list[Found]:
    """New nodes. One that came with the cluster is not a change."""
    created = [n.created_at for n in bundle.nodes if n.created_at]
    first = min(created, default=None)
    return [
        Found(cluster.node_change(n.name, "joined the cluster", n.created_at))
        for n in bundle.nodes
        if n.created_at and first and n.created_at > first + timedelta(minutes=30)
    ]


def merge(found: list[Found], entries: list[Found]) -> list[Found]:
    """The cluster's memory and the journal often hold the same change. The cluster knows when
    and how to go back; the journal knows the values before."""
    merged = list(found)
    for entry in entries:
        change = entry.change
        twin = next(
            (
                f
                for f in found
                if f.change.ref == change.ref and f.change.kind == change.kind and _same(f, entry)
            ),
            None,
        )
        if twin is None:
            merged.append(entry)
            continue
        if change.kind == "config" and change.details:
            twin.change.details, twin.parts = change.details, entry.parts
            twin.before = entry.before or twin.before
    return merged


def _same(found: Found, entry: Found) -> bool:
    at, change = found.change.at, entry.change
    if change.since is None:
        return abs(at - change.at) <= timedelta(seconds=5)
    return change.since - timedelta(seconds=5) <= at <= change.at + timedelta(seconds=5)


def _finish(found: Found, target: Target, incident: Incident) -> None:
    """How it was written, and how to go back."""
    change = found.change
    change.via = cluster.tool(found.manager)
    if change.kind != "config":
        return
    namespace, name = change.ref.split("/")[1:]
    found.mounted = target.configs.get((namespace, name), found.mounted)
    if change.details and change.details[0].what == "ConfigMap":
        change.rollback_note = "Create it again from where you keep it. KubeiQ stores no values"
        return
    keys = [d.what.removeprefix("Key ") for d in change.details]
    applied, before = found.applied, found.before
    if applied and (before is None or all(applied.get(k) == before.get(k) for k in keys)):
        change.rollback = [
            f"kubectl apply view-last-applied configmap/{name} -n {namespace} "
            f"| kubectl apply -n {namespace} -f -"
        ]
        change.rollback_note = "Puts back the values last set with kubectl apply"
    else:
        change.rollback = [f"kubectl edit configmap/{name} -n {namespace}"]
        what = ", ".join(keys[:3]) if keys else "the edited keys"
        change.rollback_note = f"Set {what} back to the earlier value. KubeiQ stores no values"
    kind, _, rest = incident.workload.partition("/")
    if kind in _KINDS:
        where, _, workload = rest.partition("/")
        change.rollback.append(f"kubectl rollout restart {kind.lower()}/{workload} -n {where}")


class _Memory:
    """What KubeiQ's database knows that bears on these incidents."""

    def __init__(self) -> None:
        self.entries: list[Found] = []
        self.incidents: list[WatchIncident] = []
        self.audits: list[AuditEvent] = []
        self.states: dict[str, ChangeState] = {}

    @classmethod
    async def load(
        cls,
        session: AsyncSession,
        cluster_id: str,
        bundle: EvidenceBundle,
        targets: dict[str, Target],
    ) -> "_Memory":
        memory = cls()
        # An incident can be older than the window; its changes are older still.
        watched = await session.scalars(
            select(WatchIncident).where(
                WatchIncident.org_id == DEFAULT_ORG,
                WatchIncident.cluster_id == cluster_id,
                or_(
                    WatchIncident.status == "open",
                    WatchIncident.resolved_at >= bundle.collected_at - 2 * relate.WINDOW,
                ),
            )
        )
        memory.incidents = list(watched.all())
        starts = [aware(i.first_seen) for i in memory.incidents if i.status == "open"]
        after = min([bundle.collected_at, *starts]) - relate.WINDOW
        if get_settings().change_journal_days:
            memory.entries = await journal.entries(session, cluster_id, after)
            refs = {ref for target in targets.values() for ref in target.refs}
            memory.states = await journal.states(session, cluster_id, refs)
        audits = await session.scalars(
            select(AuditEvent)
            .where(
                AuditEvent.org_id == DEFAULT_ORG,
                AuditEvent.cluster_id == cluster_id,
                AuditEvent.ok.is_(True),
                AuditEvent.created_at >= after,
                AuditEvent.action.like("k8s.%"),
            )
            .order_by(AuditEvent.created_at.desc())
            .limit(500)
        )
        memory.audits = list(audits.all())
        session.expunge_all()
        return memory

    def keys(self, ref: str) -> dict[str, str] | None:
        state = self.states.get(ref)
        return (state.data.get("keys") or None) if state else None

    def history(self, incident: Incident) -> relate.History:
        mine = [i for i in self.incidents if i.workload == incident.workload]
        now_open = next((i for i in mine if i.status == "open"), None)
        same = now_open if now_open and problem(now_open.title) == problem(incident.title) else None
        state = self.states.get(incident.workload)
        return relate.History(
            since=aware(state.first_seen) if state else None,
            open_since=aware(same.first_seen) if same else None,
            failing=[
                (aware(i.first_seen), aware(i.resolved_at) if i.resolved_at else None) for i in mine
            ],
        )

    def credit(self, change: Change, candidates: list[Found]) -> None:
        """Name the KubeiQ user who made it, from the audit log."""
        found = next((c for c in candidates if c.change is change), None)
        manager = found.manager if found else None
        if manager and manager not in OUR_MANAGERS:
            return  # another tool wrote it, whatever someone did here at the same time
        slack = timedelta(seconds=10)
        since = (change.since or change.at) - slack
        for audit in self.audits:
            resource, _, name = (audit.target or "").partition("/")
            kind = _RESOURCES.get(resource)
            ref = make_ref(kind, audit.namespace, name) if kind else ""
            when = aware(audit.created_at)
            if (
                ref == change.ref
                and audit.action in _AUDITED[change.kind]
                and since <= when <= change.at + slack
            ):
                change.by = audit.username
                return
