"""Cluster Security scans: start one in the background, store what it found, read it back
within the namespaces a user may see."""

import asyncio
import time
from collections import Counter
from datetime import UTC, datetime
from typing import Any

from kubernetes.client import ApiClient
from loguru import logger
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from kubeiq import __version__
from kubeiq.clusters.registry import ClusterRegistry
from kubeiq.db.models import DEFAULT_ORG, SecurityItem, SecurityScan
from kubeiq.db.session import get_sessionmaker
from kubeiq.network.models import NetworkCoverage, WorkloadCoverage
from kubeiq.network.service import coverage as network_coverage
from kubeiq.products.security import exposure, gatekeeper, merge, network, runner, tools
from kubeiq.products.security.models import SEVERITIES, ScanResult, ToolRun
from kubeiq.settings import registries

KEEP_SCANS = 10  # per cluster, for the trend
_tasks: set[asyncio.Task[None]] = set()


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


async def history(session: AsyncSession, cluster_id: str) -> list[SecurityScan]:
    rows = await session.execute(
        select(SecurityScan)
        .where(
            SecurityScan.org_id == DEFAULT_ORG,
            SecurityScan.cluster_id == cluster_id,
            SecurityScan.status == "completed",
        )
        .order_by(SecurityScan.started_at.desc())
        .limit(KEEP_SCANS)
    )
    return list(rows.scalars())


async def start(
    session: AsyncSession, registry: ClusterRegistry, cluster_id: str, username: str
) -> SecurityScan:
    current = await latest(session, cluster_id)
    if current is not None and current.status == "running":
        raise ScanBusyError("A scan of this cluster is already running")
    scan = SecurityScan(cluster_id=cluster_id, started_by=username, step="Starting")
    session.add(scan)
    await session.commit()
    task = asyncio.create_task(run(registry, scan.id, cluster_id), name=f"security-{scan.id}")
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)
    return scan


async def _update(scan_id: str, **values: Any) -> None:
    async with get_sessionmaker()() as session:
        scan = await session.get(SecurityScan, scan_id)
        if scan is not None:
            for key, value in values.items():
                setattr(scan, key, value)
            await session.commit()


async def run(registry: ClusterRegistry, scan_id: str, cluster_id: str) -> None:
    async def progress(step: str) -> None:
        await _update(scan_id, step=step)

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
        await progress("Reading network policies and Gatekeeper's results")
        state, more, own_runs = await asyncio.to_thread(read_cluster, api, name)
        results += more
        runs += own_runs
        await progress("Ranking what was found")
        try:
            exposed = await asyncio.to_thread(exposure.exposed_workloads, api)
        except Exception as exc:
            logger.debug("Could not read Services and Ingresses: {}", exc)
            exposed = set()
        # Kubescape's result first: its compliance score is the scan's score.
        results.sort(key=lambda r: r.compliance is None)
        combined = merge.combine(results, exposed)
        await save(scan_id, combined, runs, refused, state)
    except asyncio.CancelledError:
        await _update(
            scan_id,
            status="failed",
            step=None,
            error="KubeiQ stopped during the scan",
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


def read_cluster(
    api: ApiClient, name: str
) -> tuple[NetworkCoverage | None, list[ScanResult], list[ToolRun]]:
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
    return state, results, runs


def summarize(
    result: ScanResult,
    runs: list[Any],
    refused: dict[str, int],
    state: NetworkCoverage | None = None,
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
    }


async def save(
    scan_id: str,
    result: ScanResult,
    runs: list[Any],
    refused: dict[str, int],
    state: NetworkCoverage | None = None,
) -> None:
    async with get_sessionmaker()() as session:
        scan = await session.get(SecurityScan, scan_id)
        if scan is None:
            return
        rows: list[SecurityItem] = []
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
                data = v.model_copy(update={"workloads": workloads}).model_dump(mode="json")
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
        scan.summary = summarize(result, runs, refused, state)
        await session.commit()
        await prune(session, scan.cluster_id)


def _coverage_row(scan_id: str, position: int, workload: WorkloadCoverage) -> SecurityItem:
    return SecurityItem(
        scan_id=scan_id,
        type="coverage",
        position=position,
        namespace=workload.namespace,
        severity="low",  # not a finding: what is open has one of its own
        data=workload.model_dump(mode="json"),
    )


async def prune(session: AsyncSession, cluster_id: str) -> None:
    ids = (
        (
            await session.execute(
                select(SecurityScan.id)
                .where(SecurityScan.org_id == DEFAULT_ORG, SecurityScan.cluster_id == cluster_id)
                .order_by(SecurityScan.started_at.desc())
                .offset(KEEP_SCANS)
            )
        )
        .scalars()
        .all()
    )
    if ids:
        # SQLite does not enforce the cascade; delete the rows explicitly.
        await session.execute(delete(SecurityItem).where(SecurityItem.scan_id.in_(ids)))
        await session.execute(delete(SecurityScan).where(SecurityScan.id.in_(ids)))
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


async def fail_interrupted(session: AsyncSession) -> int:
    """Scans that were running when KubeiQ stopped."""
    rows = (
        (await session.execute(select(SecurityScan).where(SecurityScan.status == "running")))
        .scalars()
        .all()
    )
    for scan in rows:
        scan.status, scan.step = "failed", None
        scan.error = "KubeiQ restarted during the scan"
        scan.finished_at = datetime.now(UTC)
    await session.commit()
    return len(rows)
