"""Did it work? Watch the rollout for a bounded time and ask the same rules again.

The answer comes from the detectors that found the problem, never from a model. It is "fixed"
only when the new pods are up and the rules stay quiet for a while, "failing" only when the
problem is still there after the change took effect, and otherwise "unknown", said plainly.
"""

import asyncio
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Literal

from kubernetes.client import ApiClient
from kubernetes.client.exceptions import ApiException
from loguru import logger
from sqlalchemy import update

from kubeiq.clusters.errors import describe_error
from kubeiq.clusters.registry import ClusterRegistry
from kubeiq.collectors.models import EvidenceBundle, Scope
from kubeiq.collectors.runner import collect_evidence
from kubeiq.db.models import Fix
from kubeiq.db.session import get_sessionmaker
from kubeiq.detectors.changes import WORKLOADS
from kubeiq.detectors.models import Finding
from kubeiq.detectors.registry import run_detectors
from kubeiq.fixes import live, plan
from kubeiq.fixes.service import FixData, get, load

WATCH_FOR = 180.0  # seconds
POLL = 5.0
QUIET_FOR = 15.0  # a container that crashes at startup looks healthy for a moment
STUBBORN_FOR = 45.0  # controllers and events need a moment to catch up with a change
_SLOW = {"AutoscalerNoMetrics"}  # metrics of new pods take minutes: only the end counts
# Without these the rules did not really look.
_ESSENTIAL = {"pods", "events", "workloads"}
_KIND_NEEDS = {
    "Service": {"services"},
    "Ingress": {"services", "resources", "ingresses"},
    "HorizontalPodAutoscaler": {"resources", "horizontalpodautoscalers"},
}


@dataclass(frozen=True)
class Rollout:
    done: bool
    text: str = ""  # why it is not done
    never: bool = False  # waiting will not finish it


@dataclass(frozen=True)
class Verdict:
    verdict: Literal["fixed", "failing", "other", "unknown"]
    detail: str


def rollout(kind: str, obj: dict[str, Any]) -> Rollout:
    """Whether every pod runs the new template, from the workload's own status."""
    if kind not in WORKLOADS:
        return Rollout(done=True)
    spec, status = obj.get("spec") or {}, obj.get("status") or {}
    seen = (status.get("observedGeneration") or 0) >= (obj["metadata"].get("generation") or 0)
    strategy = spec.get("updateStrategy") or {}
    if spec.get("paused"):
        return Rollout(False, "The Deployment is paused, so its pods were not replaced", True)
    if strategy.get("type") == "OnDelete":
        return Rollout(False, "Its pods are only replaced when someone deletes them", True)
    if (strategy.get("rollingUpdate") or {}).get("partition"):
        return Rollout(False, "Its update strategy keeps some pods on the old version", True)
    if kind == "DaemonSet":
        wanted = status.get("desiredNumberScheduled") or 0
        updated = status.get("updatedNumberScheduled") or 0
        ready = status.get("numberAvailable") or 0
        total = wanted
    else:
        wanted = spec.get("replicas", 1)
        updated = status.get("updatedReplicas") or 0
        ready = status.get("availableReplicas") or 0
        total = status.get("replicas") or 0
    if seen and wanted == 0:
        return Rollout(False, "It is scaled to zero, so there are no pods to check", True)
    if seen and updated >= wanted and ready >= wanted and total <= updated:
        return Rollout(done=True)
    text = f"The rollout has not finished: {min(updated, wanted)} of {wanted} pods are new, "
    text += f"{ready} available"
    if kind == "StatefulSet":
        text += (
            ". A StatefulSet can wait for an old pod that never became ready; "
            "delete that pod to let the new one start"
        )
    return Rollout(False, text)


@dataclass(frozen=True)
class Look:
    """One round: what the rules say, and whether it already says something about the change."""

    state: Literal["quiet", "same", "other", "blind"]
    detail: str
    counts: bool


def _parse(value: str | None) -> datetime | None:
    try:
        return datetime.fromisoformat(value) if value else None
    except ValueError:
        return None


def look(data: FixData, bundle: EvidenceBundle, state: Rollout) -> Look:
    needed = _ESSENTIAL | _KIND_NEEDS.get(data.target.kind, set())
    if any(g.collector in needed for g in bundle.gaps):
        return Look("blind", "KubeiQ could not read enough of the cluster to check", False)
    target = f"{data.target.kind}/{data.target.namespace}/{data.target.name}"
    findings = [
        f
        for f in run_detectors(bundle)
        if data.workload in (f.workload, f.resource) or target in (f.workload, f.resource)
    ]
    # A pod from before the change still shows the old problem, also while it is shutting down.
    # Only pods made after it (both times are the cluster's) tell about the new version.
    since = _parse(data.written_at)
    new = {p.ref for p in bundle.pods if since and p.created_at and p.created_at >= since}
    replaces_pods = since is not None and data.target.kind in WORKLOADS

    def counts(finding: Finding) -> bool:
        if replaces_pods and finding.resource.startswith("Pod/"):
            return finding.resource in new
        return state.done

    if found := next((f for f in findings if f.type == data.problem and counts(f)), None):
        return Look("same", _say(found), True)
    rest = sorted(
        (f for f in findings if f.type != data.problem and counts(f)), key=lambda f: f.symptom
    )
    if rest:
        return Look("other", _say(rest[0]), True)
    return Look("quiet", "", state.done)


def _say(finding: Finding) -> str:
    text = " ".join((finding.cause or finding.summary).split())
    return text if len(text) <= 240 else f"{text[:239].rstrip()}…"


class Checker:
    """Runs the checks in the background and stores what they conclude."""

    def __init__(self) -> None:
        self._tasks: set[asyncio.Task[None]] = set()

    def start(self, fix_id: str, registry: ClusterRegistry) -> None:
        task = asyncio.create_task(self._run(fix_id, registry), name=f"fix-{fix_id}")
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def shutdown(self) -> None:
        for task in self._tasks:
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)

    async def run(self, fix_id: str, registry: ClusterRegistry) -> None:
        """The same check, for a caller that waits for the answer (ADR 0070)."""
        await self._run(fix_id, registry)

    async def _run(self, fix_id: str, registry: ClusterRegistry) -> None:
        async with get_sessionmaker()() as session:
            fix = await get(session, fix_id)
        data = load(fix) if fix else None
        if fix is None or data is None:
            return
        try:
            api = registry.api_client(fix.cluster_id)
            verdict = await watch(api, fix.cluster_id, data, lambda: self._stopped(fix_id))
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("The check of fix {} failed: {}", fix_id, describe_error(exc))
            verdict = Verdict("unknown", describe_error(exc))
        if verdict is None:
            return
        async with get_sessionmaker()() as session:
            await session.execute(
                update(Fix)
                .where(Fix.id == fix_id, Fix.status == "applied")
                .values(
                    verdict=verdict.verdict,
                    verdict_detail=verdict.detail or None,
                    checked_at=datetime.now(UTC),
                )
            )
            await session.commit()

    async def _stopped(self, fix_id: str) -> bool:
        async with get_sessionmaker()() as session:
            fix = await get(session, fix_id)
        return fix is None or fix.status != "applied"


async def watch(api: ApiClient, cluster_id: str, data: FixData, stopped: Any) -> Verdict | None:
    """None when the fix was undone meanwhile."""
    scope = Scope(cluster_id=cluster_id, namespace=data.target.namespace)
    started = time.monotonic()
    state, since = "", started  # what the rules have been saying, and since when
    last = Look("blind", "The cluster did not answer", False)
    waiting = ""
    while True:
        if await stopped():
            return None
        try:
            now = await asyncio.to_thread(live.get, api, data.path)
        except ApiException as exc:
            if exc.status == 404:
                return Verdict("unknown", "The object was deleted after the change")
            now = None
        except Exception:
            now = None
        if now is not None:
            if not plan.holds(now, data.edits, "after"):
                return Verdict("other", "Something changed the value back after it was applied")
            progress = rollout(data.target.kind, now)
            waiting = progress.text
            if progress.never:
                return Verdict("unknown", waiting)
            last = look(data, await collect_evidence(api, scope), progress)
        clock = time.monotonic()
        if last.state != state or not last.counts:
            state, since = last.state, clock
        held = clock - since
        if last.counts and last.state == "quiet" and held >= QUIET_FOR:
            return Verdict("fixed", "")
        patient = data.problem in _SLOW and last.state == "same"
        if last.counts and last.state in ("same", "other") and held >= STUBBORN_FOR and not patient:
            return _bad(last)
        if clock - started >= WATCH_FOR:
            if last.counts and last.state in ("same", "other"):
                return _bad(last)
            return Verdict("unknown", last.detail or waiting or "It needs more time")
        await asyncio.sleep(POLL)


def _bad(found: Look) -> Verdict:
    return Verdict("failing" if found.state == "same" else "other", found.detail)


checker = Checker()
