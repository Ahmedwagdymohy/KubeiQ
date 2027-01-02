"""Runs investigations in the background and records their progress.

In-process asyncio tasks bounded by a semaphore. The scaling path is a Redis-backed queue with
worker pods; the API contract (create -> stream events -> fetch result) stays the same.
"""

import asyncio
import itertools
from collections.abc import Callable
from datetime import UTC, datetime
from functools import lru_cache

from loguru import logger
from sqlalchemy.ext.asyncio import AsyncSession

from kubeiq.agent import budget
from kubeiq.agent.connection import Task
from kubeiq.agent.diagnosis import DiagnosisReport
from kubeiq.agent.llm import LLMClient
from kubeiq.agent.routing import get_llm
from kubeiq.agent.service import NO_LLM_NOTE, diagnose
from kubeiq.changes.service import ChangeFinder
from kubeiq.clusters.base import ClusterNotFoundError
from kubeiq.clusters.errors import describe_error
from kubeiq.clusters.registry import ClusterRegistry, get_registry
from kubeiq.collectors.models import ProgressEvent, Scope
from kubeiq.core import toolcalls
from kubeiq.core.config import Settings, get_settings
from kubeiq.db.models import Investigation
from kubeiq.db.session import get_sessionmaker
from kubeiq.intake import service as intake
from kubeiq.investigations import repository
from kubeiq.investigations.broker import EventBroker
from kubeiq.investigations.models import EventOut
from kubeiq.mcp_sources import agent as outside
from kubeiq.metrics import service as metric_service
from kubeiq.runbooks.service import for_incidents
from kubeiq.settings.ai import effective_settings

NOT_FOR_ALERTS = (
    "KubeiQ could not pin down the cause, and this alert source does not use the AI model. "
    "Investigate again for a deeper look"
)


class InvestigationRunner:
    def __init__(self, settings: Settings, registry: ClusterRegistry, broker: EventBroker) -> None:
        self.settings = settings
        self.registry = registry
        self.broker = broker
        self._slots = asyncio.Semaphore(settings.max_concurrent_investigations)
        self._tasks: set[asyncio.Task[None]] = set()
        self._sequences: dict[str, itertools.count[int]] = {}
        # The person who started each running investigation, for the activity log. Not kept
        # across a restart: an investigation picked up again then runs as nobody's.
        self._started_by: dict[str, str] = {}
        # Told the id of every investigation that ended (Alert Intake waits for its own).
        self.on_finish: Callable[[str], None] | None = None

    def start(self, investigation: Investigation, started_by: str | None = None) -> None:
        investigation_id = investigation.id
        if started_by:
            self._started_by[investigation_id] = started_by
        task = asyncio.create_task(
            self._run(investigation_id), name=f"investigation-{investigation_id}"
        )
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        task.add_done_callback(lambda _: self._started_by.pop(investigation_id, None))

    async def shutdown(self) -> None:
        for task in self._tasks:
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)

    async def _record(self, investigation_id: str, event: ProgressEvent) -> None:
        # Assigned before any await, so concurrent events get unique, ordered numbers.
        seq = next(self._sequences.setdefault(investigation_id, itertools.count(1)))
        async with get_sessionmaker()() as session:
            stored = await repository.add_event(
                session, investigation_id, seq, event.step, event.status, event.detail
            )
        self.broker.publish(investigation_id, EventOut.model_validate(stored))

    async def _run(self, investigation_id: str) -> None:
        async def progress(event: ProgressEvent) -> None:
            await self._record(investigation_id, event)

        async with self._slots, get_sessionmaker()() as session:
            investigation = await repository.get(session, investigation_id)
            if investigation is None:
                return
            # Saved Settings (AI model, limits) apply from the next investigation on.
            settings = await effective_settings(session, self.settings)
            llm: LLMClient | None = await get_llm(session, self.settings, Task.INVESTIGATION)
            note = NO_LLM_NOTE
            brief = None
            if investigation.origin:
                brief = await intake.brief(session, investigation.id, investigation.origin)
                if llm is not None and not brief.use_model:
                    llm, note = None, NOT_FOR_ALERTS
            if llm is not None and await budget.exhausted(session, settings):
                llm, note = None, budget.BUDGET_REACHED
            await repository.mark_running(session, investigation, llm.model if llm else None)
            try:
                api = self.registry.api_client(investigation.cluster_id)
                alerted = investigation_id if investigation.origin else None
                scope = Scope(
                    cluster_id=investigation.cluster_id, namespace=investigation.namespace
                )
                # Read-only tools of other systems an admin allowed: only with a model.
                external = (
                    await outside.load_quietly(
                        session,
                        f"investigation {investigation.id}",
                        self._started_by.get(investigation_id),
                    )
                    if llm is not None
                    else None
                )
                with toolcalls.acting(
                    "doctor",
                    actor=investigation.started_by or "kubeiq",
                    session=investigation.id,
                    cluster_id=investigation.cluster_id,
                ):
                    report = await diagnose(
                        api,
                        scope,
                        settings,
                        llm,
                        progress,
                        no_llm_note=note,
                        changes=ChangeFinder(investigation.cluster_id),
                        brief=brief,
                        memory=True,
                        external=external,
                        runbooks=lambda problems: for_incidents(problems, alerted),
                        about=f"investigation {investigation.id}",
                        metrics=await metric_service.source_for(
                            session, self.registry, investigation.cluster_id
                        ),
                    )
            except asyncio.CancelledError:
                _count(investigation, llm)
                await repository.mark_failed(session, investigation, "Cancelled during shutdown")
                raise
            except ClusterNotFoundError as exc:
                _count(investigation, llm)
                await self._fail(session, investigation, str(exc))
            except Exception as exc:
                logger.exception("Investigation {} failed", investigation_id)
                _count(investigation, llm)
                await self._fail(session, investigation, describe_error(exc))
            else:
                count = len(report.diagnoses)
                if report.healthy:
                    detail = "No problems found. The cluster looks healthy"
                elif not count:
                    detail = "No problems found, but not everything could be read"
                else:
                    detail = f"{count} issue{'' if count == 1 else 's'} diagnosed"
                # Final event first, then status: anyone who sees a finished status
                # is guaranteed to find the complete timeline.
                await progress(ProgressEvent(step="done", status="completed", detail=detail))
                _count(investigation, llm)
                investigation.llm_model = report.llm_model or investigation.llm_model
                await repository.mark_completed(session, investigation, report)
                await _keep_conclusions(session, investigation, report)
                # Alert Intake says what it found itself, once, tied to the alert.
                if report.diagnoses and not investigation.origin:
                    from kubeiq.notifications.engine import investigation_finished

                    task = asyncio.create_task(
                        investigation_finished(investigation.cluster_id, investigation.id, report)
                    )
                    _background.add(task)
                    task.add_done_callback(_background.discard)
            finally:
                self.broker.close(investigation_id)
                self._sequences.pop(investigation_id, None)
                if self.on_finish:
                    self.on_finish(investigation_id)

    async def _fail(self, session: AsyncSession, investigation: Investigation, error: str) -> None:
        await self._record(
            investigation.id, ProgressEvent(step="done", status="failed", detail=error)
        )
        await repository.mark_failed(session, investigation, error)


async def _keep_conclusions(
    session: AsyncSession, investigation: Investigation, report: DiagnosisReport
) -> None:
    """What the AI concluded, counted once per outage when Watch has it on record."""
    from kubeiq.memory.conclusions import Concluded, try_record
    from kubeiq.watch import service as watch

    found = [d for d in report.diagnoses if d.source == "ai"]
    if not found:
        return
    at = investigation.started_at or investigation.created_at
    cluster_id, workloads = investigation.cluster_id, [d.workload for d in found]
    known = await watch.during(session, cluster_id, workloads, at)
    concluded = []
    for diagnosis in found:
        incident = known.get(diagnosis.workload)
        occasion = incident.id if incident else investigation.id
        concluded.append(Concluded(diagnosis, investigation.id, occasion))
    await try_record(session, cluster_id, concluded, datetime.now(UTC))


def _count(investigation: Investigation, llm: LLMClient | None) -> None:
    """Keep what the run used, however it ended."""
    usage = getattr(llm, "usage", None)
    investigation.tokens = usage.tokens if usage else None
    investigation.cost = usage.cost if usage else None


_background: set[asyncio.Task[None]] = set()  # alert tasks, kept until they finish


@lru_cache
def get_broker() -> EventBroker:
    return EventBroker()


@lru_cache
def get_runner() -> InvestigationRunner:
    return InvestigationRunner(get_settings(), get_registry(), get_broker())
