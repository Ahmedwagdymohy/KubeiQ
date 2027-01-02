"""Cluster Security scans: start one in the background, store what it found, read it back
within the namespaces a user may see."""

import asyncio
import time
from collections import Counter
from datetime import UTC, datetime, timedelta
from typing import Any

from kubernetes.client import ApiClient
from loguru import logger
from sqlalchemy import delete, func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from kubeiq import __version__
from kubeiq.clusters import meta
from kubeiq.clusters.registry import ClusterRegistry
from kubeiq.db.models import DEFAULT_ORG, SecurityItem, SecurityScan, SecuritySchedule
from kubeiq.db.session import get_sessionmaker
from kubeiq.network.models import NetworkCoverage, WorkloadCoverage
from kubeiq.network.service import coverage as network_coverage
from kubeiq.notifications import outbox
from kubeiq.products.security import (
    acceptances,
    announce,
    compare,
    exposure,
    gatekeeper,
    inuse,
    merge,
    network,
    nodes,
    reports,
    runner,
    supply,
    tools,
)
from kubeiq.products.security.inuse import RuntimeUse
from kubeiq.products.security.models import (
    SEVERITIES,
    Comparison,
    FixedItem,
    NodeChecks,
    ScanResult,
    ToolRun,
    Vulnerability,
)
from kubeiq.settings import registries

# Per cluster. The newest scans stay whole; of older ones the score and the counts are left, one
# scan for each day.
KEEP_SCANS = 10
KEEP_DAYS = 90
KEEP_FAILED = 10
# The process that runs a scan says so every BEAT. After STALE without a word it is gone.
BEAT = 20.0
STALE = timedelta(minutes=2)
STOPPED = "KubeiQ stopped during the scan"
_KEPT_NUMBERS = ("findings", "vulnerabilities", "fixable", "images")
_tasks: dict[str, asyncio.Task[None]] = {}  # the scans of this process


class ScanBusyError(RuntimeError):
    pass


async def latest(session: AsyncSession, cluster_id: str) -> SecurityScan | None:
    return (
        await session.execute(
            select(SecurityScan)
            .where(SecurityScan.org_id == DEFAULT_ORG, SecurityScan.cluster_id == cluster_id)
            .order_by(SecurityScan.started_at.desc())
            .limit(1)
        )
    ).scalar_one_or_none()


async def latest_completed(session: AsyncSession, cluster_id: str) -> SecurityScan | None:
    return (
        await session.execute(
            select(SecurityScan)
            .where(
                SecurityScan.org_id == DEFAULT_ORG,
                SecurityScan.cluster_id == cluster_id,
                SecurityScan.status == "completed",
            )
            .order_by(SecurityScan.started_at.desc())
            .limit(1)
        )
    ).scalar_one_or_none()


async def latest_scheduled(session: AsyncSession, cluster_id: str) -> SecurityScan | None:
    scan: SecurityScan | None = await session.scalar(
        select(SecurityScan)
        .where(
            SecurityScan.org_id == DEFAULT_ORG,
            SecurityScan.cluster_id == cluster_id,
            SecurityScan.trigger == "schedule",
        )
        .order_by(SecurityScan.started_at.desc())
        .limit(1)
    )
    return scan


async def history(session: AsyncSession, cluster_id: str) -> list[SecurityScan]:
    """The finished scans that are kept, newest first."""
    rows = await session.execute(
        select(SecurityScan)
        .where(
            SecurityScan.org_id == DEFAULT_ORG,
            SecurityScan.cluster_id == cluster_id,
            SecurityScan.status == "completed",
        )
        .order_by(SecurityScan.started_at.desc())
        .limit(KEEP_SCANS + KEEP_DAYS + 1)
    )
    return list(rows.scalars())


async def start(
    session: AsyncSession,
    registry: ClusterRegistry,
    cluster_id: str,
    username: str,
    trigger: str = "manual",
) -> SecurityScan:
    """One scan of a cluster at a time. The database decides that, not this process alone."""
    await sweep(session)
    scan = SecurityScan(
        cluster_id=cluster_id,
        started_by=username,
        step="Starting",
        trigger=trigger,
        heartbeat_at=datetime.now(UTC),
    )
    session.add(scan)
    try:
        await session.commit()
    except IntegrityError as exc:
        await session.rollback()
        raise ScanBusyError("A scan of this cluster is already running") from exc
    task = asyncio.create_task(run(registry, scan.id, cluster_id), name=f"security-{scan.id}")
    _tasks[scan.id] = task
    task.add_done_callback(lambda _: _tasks.pop(scan.id, None))
    return scan


async def shutdown() -> None:
    """Stop this process's scans and say so in the database."""
    tasks = list(_tasks.values())
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)


async def _update(scan_id: str, **values: Any) -> None:
    """Nothing when the scan has been given up on meanwhile."""
    async with get_sessionmaker()() as session:
        await session.execute(
            update(SecurityScan)
            .where(SecurityScan.id == scan_id, SecurityScan.status == "running")
            .values(**values)
            .execution_options(synchronize_session=False)
        )
        await session.commit()


async def _beat(scan_id: str) -> None:
    while True:
        await asyncio.sleep(BEAT)
        try:
            await _update(scan_id, heartbeat_at=datetime.now(UTC))
        except Exception as exc:
            logger.debug("Could not note that scan {} is alive: {}", scan_id, exc)


async def run(registry: ClusterRegistry, scan_id: str, cluster_id: str) -> None:
    async def progress(step: str) -> None:
        await _update(scan_id, step=step)

    beat = asyncio.create_task(_beat(scan_id))
    try:
        api = registry.api_client(cluster_id)
        name = registry.get_cluster(cluster_id).name
        async with get_sessionmaker()() as session:
            credentials, broken = await registries.credentials(session)
        results, runs, refused = await runner.scan(api, name, tools.TOOLS, progress, credentials)
        for run_ in runs:
            if run_.tool == "trivy" and broken:
                run_.notes.append(
                    f"The saved password for {', '.join(broken)} can no longer be read. Enter it "
                    "again in Settings"
                )
        if not results:
            errors = "; ".join(f"{r.tool}: {r.error}" for r in runs if r.error)
            raise RuntimeError(errors or "No scanner finished")
        await progress("Reading network policies, node checks and the cluster's own reports")
        state, more, own_runs, checks = await asyncio.to_thread(read_cluster, api, name)
        results += more
        runs += own_runs
        await progress("Ranking what was found")
        in_use = await asyncio.to_thread(inuse.collect, api)
        try:
            exposed = await asyncio.to_thread(exposure.exposed_workloads, api)
        except Exception as exc:
            logger.debug("Could not read Services and Ingresses: {}", exc)
            exposed = set()
        # Kubescape's result first: its compliance score is the scan's score.
        results.sort(key=lambda r: r.compliance is None)
        # Marked once the scanners' rows are one, so the numbers count each vulnerability once.
        usage: list[RuntimeUse] = []
        combined = merge.combine(
            results, exposed, lambda found: usage.append(inuse.mark(found, in_use))
        )
        merge.stamp(combined, {r.tool: r.version for r in runs})
        await save(scan_id, combined, runs, refused, state, checks, name, usage[0])
    except asyncio.CancelledError:
        await _update(
            scan_id,
            status="failed",
            step=None,
            error=STOPPED,
            finished_at=datetime.now(UTC),
        )
        raise
    except Exception as exc:
        logger.warning("Security scan of {} failed: {}", cluster_id, exc)
        await _update(
            scan_id,
            status="failed",
            step=None,
            error=str(exc)[:1000],
            finished_at=datetime.now(UTC),
        )
    finally:
        beat.cancel()


def read_cluster(
    api: ApiClient, name: str
) -> tuple[NetworkCoverage | None, list[ScanResult], list[ToolRun], NodeChecks]:
    """What KubeiQ works out itself, beside the scanners. What cannot be read is noted on the run
    and never fails the scan."""
    results: list[ScanResult] = []
    runs: list[ToolRun] = []
    state: NetworkCoverage | None = None
    started = time.monotonic()
    own = ToolRun(tool="kubeiq", version=__version__, ok=True)
    try:
        state = network_coverage(api)
        own.notes = state.missing
        results.append(ScanResult(findings=network.findings(state, name), coverage=state.workloads))
    except Exception as exc:
        logger.warning("Could not read the network coverage: {}", exc)
        own.ok, own.error = False, "The network policies could not be read"
    own.seconds = round(time.monotonic() - started, 1)
    runs.append(own)
    started = time.monotonic()
    try:
        if (found := gatekeeper.collect(api)) is not None:
            result, notes = found
            results.append(result)
            seconds = round(time.monotonic() - started, 1)
            runs.append(
                ToolRun(tool="gatekeeper", version="", ok=True, seconds=seconds, notes=notes)
            )
    except Exception as exc:
        logger.warning("Could not read Gatekeeper's results: {}", exc)
        runs.append(
            ToolRun(tool="gatekeeper", version="", ok=False, error="Its results could not be read")
        )
    started = time.monotonic()
    try:
        checks, on_nodes = nodes.collect(api)
    except Exception as exc:
        logger.warning("Could not read the node checks: {}", exc)
        checks, on_nodes = NodeChecks(state="unknown", note="They could not be read"), None
    if on_nodes is not None:
        results.append(on_nodes)
    if (run_ := nodes.tool_run(checks, time.monotonic() - started)) is not None:
        runs.append(run_)
    try:
        for read in reports.collect(api):
            results.append(read.result)
            runs.append(read.run())
    except Exception as exc:
        logger.warning("Could not read the reports in the cluster: {}", exc)
    return state, results, runs, checks


def summarize(
    result: ScanResult,
    runs: list[Any],
    refused: dict[str, int],
    state: NetworkCoverage | None = None,
    checks: NodeChecks | None = None,
    comparison: Comparison | None = None,
    usage: RuntimeUse | None = None,
) -> dict[str, Any]:
    findings = Counter(f.severity for f in result.findings)
    vulns = Counter(v.severity for v in result.vulnerabilities)
    return {
        "findings": {s: findings.get(s, 0) for s in SEVERITIES},
        "vulnerabilities": {s: vulns.get(s, 0) for s in SEVERITIES},
        "fixable": sum(1 for v in result.vulnerabilities if v.fixed),
        "images": result.images,
        "images_failed": [i.model_dump() for i in result.images_failed[:500]],
        "frameworks": [f.model_dump() for f in result.frameworks],
        "tools": [r.model_dump() for r in runs],
        "refused": refused,
        "categories": dict(Counter(f.category for f in result.findings)),
        # The workloads themselves are rows, so each user sees their own.
        "network": state.model_dump(mode="json", exclude={"workloads"}) if state else None,
        "rules": [r.model_dump() for r in result.rules],
        "nodes": checks.model_dump(mode="json") if checks else None,
        "comparison": comparison.model_dump(mode="json") if comparison else None,
        "in_use": usage.model_dump() if usage else None,
    }


async def save(
    scan_id: str,
    result: ScanResult,
    runs: list[Any],
    refused: dict[str, int],
    state: NetworkCoverage | None = None,
    checks: NodeChecks | None = None,
    cluster: str | None = None,
    usage: RuntimeUse | None = None,
) -> None:
    async with get_sessionmaker()() as session:
        scan = await session.get(SecurityScan, scan_id)
        if scan is None or scan.status != "running":
            return  # given up on: another process may be scanning by now
        before = await compare.load(session, scan.cluster_id, runs)
        usable = {n.name for n in checks.nodes if n.state == "ok"} if checks else set()
        change = await asyncio.to_thread(compare.compare, result, runs, before, usable)
        for f in result.findings:
            f.new = f.key in change.findings
        for v in result.vulnerabilities:
            v.new = False  # set below, by workload
        rows: list[SecurityItem] = [
            _fixed_row(scan_id, i, item) for i, item in enumerate(change.fixed)
        ]
        for i, f in enumerate(result.findings):
            rows.append(
                SecurityItem(
                    scan_id=scan_id,
                    type="finding",
                    position=i,
                    namespace=f.target.namespace,
                    severity=f.severity,
                    data=f.model_dump(mode="json"),
                )
            )
        for i, v in enumerate(result.vulnerabilities):
            namespaces = {w.namespace for w in v.workloads}
            # One row per namespace that runs the image, so each user sees their own.
            for namespace in sorted(namespaces, key=lambda n: n or "") or [None]:
                workloads = [w for w in v.workloads if w.namespace == namespace]
                new = any(
                    (v.image, v.id, v.package, w.ref) in change.vulnerabilities for w in workloads
                )
                v.new = v.new or new
                # Each namespace's row says what its own workloads load, and no other's.
                mine = {"workloads": workloads, "new": new, "loaded": inuse.overall(workloads)}
                data = v.model_copy(update=mine).model_dump(mode="json")
                rows.append(
                    SecurityItem(
                        scan_id=scan_id,
                        type="vulnerability",
                        position=i,
                        namespace=namespace,
                        severity=v.severity,
                        data=data,
                    )
                )
        for i, c in enumerate(result.controls):
            rows.append(
                SecurityItem(
                    scan_id=scan_id,
                    type="control",
                    position=i,
                    namespace=None,
                    severity=c.severity,
                    data=c.model_dump(mode="json"),
                )
            )
        for i, w in enumerate(result.coverage):
            rows.append(_coverage_row(scan_id, i, w))
        session.add_all(rows)
        scan.status = "completed"
        scan.step = None
        scan.finished_at = datetime.now(UTC)
        scan.score = merge.score(result)
        scan.summary = summarize(result, runs, refused, state, checks, change.comparison, usage)
        # What someone accepted is not news, also when it is new on another object.
        acceptances.mark(
            await acceptances.active(session, scan.cluster_id),
            result.findings,
            result.vulnerabilities,
        )
        supply.apply_vex(result.vulnerabilities, await supply.statements(session))
        if message := announce.message(
            scan_id, scan.cluster_id, await _cluster_name(session, scan.cluster_id, cluster), result
        ):
            await outbox.put(session, message)
        await session.commit()
        await prune(session, scan.cluster_id)


async def _cluster_name(session: AsyncSession, cluster_id: str, name: str | None) -> str:
    named = (await meta.get(session, cluster_id)).display_name
    return named or name or cluster_id.partition(":")[2] or cluster_id


def _fixed_row(scan_id: str, position: int, item: FixedItem) -> SecurityItem:
    return SecurityItem(
        scan_id=scan_id,
        type="fixed",
        position=position,
        namespace=item.target.namespace,
        severity=item.severity,
        data=item.model_dump(mode="json"),
    )


def _coverage_row(scan_id: str, position: int, workload: WorkloadCoverage) -> SecurityItem:
    return SecurityItem(
        scan_id=scan_id,
        type="coverage",
        position=position,
        namespace=workload.namespace,
        severity="low",  # not a finding: what is open has one of its own
        data=workload.model_dump(mode="json"),
    )


async def prune(session: AsyncSession, cluster_id: str, now: datetime | None = None) -> None:
    """Keep the newest scans whole, the numbers of one scan a day after that, and drop the rest.
    Failed scans are counted apart: ten bad nights do not push out the last good result."""
    now = now or datetime.now(UTC)
    rows = await session.execute(
        select(SecurityScan.id, SecurityScan.status, SecurityScan.started_at, SecurityScan.detailed)
        .where(SecurityScan.org_id == DEFAULT_ORG, SecurityScan.cluster_id == cluster_id)
        .order_by(SecurityScan.started_at.desc())
    )
    scans = rows.all()
    done = [s for s in scans if s.status == "completed"]
    drop = [s.id for s in scans if s.status == "failed"][KEEP_FAILED:]
    thin: list[str] = []
    days: set[str] = set()
    for scan in done[KEEP_SCANS:]:
        day = scan.started_at.date().isoformat()
        if day in days or now - scan.started_at > timedelta(days=KEEP_DAYS):
            drop.append(scan.id)
            continue
        days.add(day)
        if scan.detailed:
            thin.append(scan.id)
    if not drop and not thin:
        return
    # SQLite does not enforce the cascade; delete the rows explicitly.
    await session.execute(delete(SecurityItem).where(SecurityItem.scan_id.in_(drop + thin)))
    await session.execute(delete(SecurityScan).where(SecurityScan.id.in_(drop)))
    for scan_id in thin:
        old = await session.get(SecurityScan, scan_id)
        if old is not None:
            old.summary = {k: old.summary[k] for k in _KEPT_NUMBERS if k in (old.summary or {})}
            old.ai_summary, old.detailed = None, False
    await session.commit()


async def forget_clusters(session: AsyncSession, cluster_ids: set[str]) -> None:
    """These clusters were removed: their schedule, scans and results go too."""
    scans = select(SecurityScan.id).where(SecurityScan.cluster_id.in_(cluster_ids))
    await session.execute(
        delete(SecurityItem)
        .where(SecurityItem.scan_id.in_(scans))
        .execution_options(synchronize_session=False)
    )
    await session.execute(delete(SecurityScan).where(SecurityScan.cluster_id.in_(cluster_ids)))
    await session.execute(
        delete(SecuritySchedule).where(SecuritySchedule.cluster_id.in_(cluster_ids))
    )
    await acceptances.forget_clusters(session, cluster_ids)
    await session.commit()


async def items(
    session: AsyncSession,
    scan_id: str,
    kind: str,
    namespaces: set[str] | None,
) -> list[dict[str, Any]]:
    """Rows of one type, in rank order, limited to what the user may see: their namespaces,
    and cluster-scoped objects only with access to the whole cluster (namespaces None)."""
    query = select(SecurityItem.data).where(
        SecurityItem.scan_id == scan_id, SecurityItem.type == kind
    )
    if namespaces is not None:
        query = query.where(SecurityItem.namespace.in_(sorted(namespaces)))
    rows = await session.execute(query.order_by(SecurityItem.position, SecurityItem.id))
    return list(rows.scalars())


def whole_vulnerabilities(rows: list[dict[str, Any]]) -> list[Vulnerability]:
    """A vulnerability is stored once per namespace that runs the image: put the workloads back
    together."""
    merged: dict[tuple[str, str, str], Vulnerability] = {}
    for row in rows:
        v = Vulnerability.model_validate(row)
        key = (v.image, v.id, v.package)
        if key in merged:
            merged[key].workloads.extend(v.workloads)
            merged[key].new |= v.new
            merged[key].loaded = inuse.overall(merged[key].workloads)
        else:
            merged[key] = v
    return list(merged.values())


async def count_for(session: AsyncSession, scan_id: str, namespaces: set[str]) -> dict[str, int]:
    rows = await session.execute(
        select(SecurityItem.severity, func.count())
        .where(
            SecurityItem.scan_id == scan_id,
            SecurityItem.type == "finding",
            SecurityItem.namespace.in_(sorted(namespaces)),
        )
        .group_by(SecurityItem.severity)
    )
    found = {str(severity): int(n) for severity, n in rows.all()}
    return {s: int(found.get(s, 0)) for s in SEVERITIES}


async def sweep(session: AsyncSession, now: datetime | None = None) -> int:
    """Give up on scans whose process is gone. Those of a process that is alive go on: several can
    share the database, so a start of one says nothing about the others' scans."""
    alive = func.coalesce(SecurityScan.heartbeat_at, SecurityScan.started_at)
    now = now or datetime.now(UTC)
    gone = await session.scalars(
        select(SecurityScan.id).where(
            SecurityScan.status == "running",
            alive < now - STALE,
            SecurityScan.id.not_in(list(_tasks)),
        )
    )
    ids = list(gone.all())
    if ids:
        await session.execute(
            update(SecurityScan)
            .where(SecurityScan.id.in_(ids), SecurityScan.status == "running")
            .values(status="failed", step=None, error=STOPPED, finished_at=now)
            .execution_options(synchronize_session=False)
        )
        await session.commit()
    return len(ids)
