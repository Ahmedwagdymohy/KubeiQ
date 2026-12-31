"""The Watch loop: scan each watched cluster with the same engine as Cluster Doctor and keep
its incidents current. Rules only unless an admin turns the model on, and then within the
daily budget."""

import asyncio
from datetime import UTC, datetime, timedelta

from loguru import logger

from kubeiq.agent import budget
from kubeiq.agent.connection import Task
from kubeiq.agent.diagnosis import DiagnosisReport
from kubeiq.agent.llm import LLMClient
from kubeiq.agent.routing import get_llm
from kubeiq.agent.service import diagnose
from kubeiq.auth import membership
from kubeiq.auth import repository as auth_repository
from kubeiq.autofix import engine as autofix
from kubeiq.changes import journal
from kubeiq.changes.models import problem
from kubeiq.changes.service import ChangeFinder
from kubeiq.clusters.registry import ClusterRegistry
from kubeiq.collectors.models import Scope
from kubeiq.core.config import Settings, get_settings
from kubeiq.db.models import WatchIncident
from kubeiq.db.session import get_sessionmaker
from kubeiq.memory import service as memory
from kubeiq.memory.conclusions import Concluded
from kubeiq.memory.conclusions import record as record_conclusions
from kubeiq.metrics import service as metric_service
from kubeiq.rollouts import service as rollouts
from kubeiq.runbooks.service import for_incidents
from kubeiq.settings.ai import effective_settings
from kubeiq.watch import service

SCAN_TIMEOUT = 120
TICK_SECONDS = 30.0
last_scan: datetime | None = None


async def scan_cluster(
    registry: ClusterRegistry, cluster_id: str, settings: Settings, use_model: bool, now: datetime
) -> bool:
    """One cluster: diagnose everything in it and apply the result. False when it failed."""
    status = await registry.check(cluster_id)
    if not status.reachable or status.can_read is False:
        return False  # unknown, not healthy: its incidents stay as they are
    api = registry.api_client(cluster_id)
    llm: LLMClient | None = None
    known: set[str] = set()
    async with get_sessionmaker()() as session:
        open_now = await service.open_incidents(session, cluster_id)
        # What changed before an incident does not change while it lasts: looked up once.
        looked = {
            i.workload: problem(i.title) for i in open_now if service.changes_of(i) is not None
        }
        if use_model and not await budget.exhausted(session, settings):
            llm = await get_llm(session, get_settings(), Task.WATCH)
            # The model looks at an incident once, when it is new.
            known = {i.workload for i in open_now}
        metrics = await metric_service.source_for(session, registry, cluster_id)
    finder = ChangeFinder(cluster_id, record=True, known=looked)
    report = await asyncio.wait_for(
        diagnose(
            api,
            Scope(cluster_id=cluster_id),
            settings,
            llm,
            skip_ai=known,
            changes=finder,
            memory=True,
            runbooks=lambda problems: for_incidents(problems, None),
            about="Watch scan",
            metrics=metrics,
        ),
        SCAN_TIMEOUT,
    )
    async with get_sessionmaker()() as session:
        opened, resolved = await service.sync(session, report, now)
        interval = timedelta(minutes=(await service.load(session)).interval_minutes)
    await _remember(report, opened, resolved, finder, now)
    await rollouts.after_scan(
        api, report, cluster_id.split(":", 1)[-1], now, rollouts.late_after(interval)
    )
    # Fixes an admin allowed to run on their own (ADR 0070). Off unless turned on.
    autofix.runner.start(registry, await autofix.consider(registry, report, now))
    if opened or resolved:
        logger.info(
            "Watch {}: {} new, {} resolved, {} open",
            cluster_id,
            len(opened),
            len(resolved),
            len(report.diagnoses),
        )
    return True


async def _remember(
    report: DiagnosisReport,
    opened: list[WatchIncident],
    resolved: list[WatchIncident],
    finder: ChangeFinder,
    now: datetime,
) -> None:
    """Team Memory: how the resolved ones ended, and what the AI concluded. Never raises: Watch
    goes on without it."""
    cluster_id = report.cluster_id
    try:
        async with get_sessionmaker()() as session:
            back = {s.id for i in opened if (s := service.signature_of(i))}
            await memory.reopened(session, cluster_id, back, now)
            ended = [
                memory.Ended(i, signature, service.began(i), i.last_seen)
                for i in resolved
                if (signature := service.signature_of(i))
            ]
            interval = timedelta(minutes=(await service.load(session)).interval_minutes)
            await memory.remember(session, ended, finder, interval, now)
            concluded = [d for d in report.diagnoses if d.source == "ai"]
            if concluded:
                ids = {i.workload: i.id for i in await service.open_incidents(session, cluster_id)}
                found = [
                    Concluded(d, ids[d.workload], ids[d.workload])
                    for d in concluded
                    if d.workload in ids
                ]
                await record_conclusions(session, cluster_id, found, now)
    except Exception as exc:
        logger.warning("Watch {}: endings not kept: {}", cluster_id, type(exc).__name__)


async def scan_once(registry: ClusterRegistry, now: datetime | None = None) -> int:
    """Scan every watched cluster. Returns how many were scanned."""
    global last_scan
    now = now or datetime.now(UTC)
    async with get_sessionmaker()() as session:
        watch = await service.load(session)
        if not watch.enabled:
            return 0
        settings = await effective_settings(session, get_settings())
        wanted = await auth_repository.project_clusters(session)
        hidden = await membership.hidden(session)
    clusters = [c.id for c in registry.list_clusters() if c.id in wanted and c.id not in hidden]
    scanned = 0
    for cluster_id in clusters:
        try:
            scanned += await scan_cluster(registry, cluster_id, settings, watch.use_model, now)
        except Exception as exc:
            logger.debug("Watch scan failed for {}: {}", cluster_id, exc)
    async with get_sessionmaker()() as session:
        await service.drop_cluster(session, set(clusters))
        await service.forget_old(session, now)
        await memory.prune(session, now, {c.id for c in registry.list_clusters()})
        await journal.prune(session, set(clusters), settings.change_journal_days, now)
    last_scan = now
    return scanned


async def run_forever(registry: ClusterRegistry) -> None:
    """Checks the saved interval on every tick, so a change in Settings applies at once."""
    while True:
        try:
            async with get_sessionmaker()() as session:
                watch = await service.load(session)
            due = last_scan is None or datetime.now(UTC) - last_scan >= timedelta(
                minutes=watch.interval_minutes
            )
            if watch.enabled and due:
                await scan_once(registry)
        except Exception:
            logger.exception("Watch scan failed")
        await asyncio.sleep(TICK_SECONDS)
