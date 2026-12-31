"""End-to-end diagnosis: collect -> detect -> correlate -> rules or AI per incident."""

import asyncio
import time
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Any, Literal

from kubernetes.client import ApiClient
from loguru import logger

from kubeiq.agent.agent import AgentFailedError, Outside, Tools, investigate
from kubeiq.agent.audited import AuditedTools
from kubeiq.agent.diagnosis import Diagnosis, DiagnosisReport, from_agent, from_rules
from kubeiq.agent.llm import AnsweredBy, LLMClient, LLMError
from kubeiq.agent.scoped import ScopedTools
from kubeiq.agent.tools import TOOL_SPECS, AgentTools
from kubeiq.changes.models import Change
from kubeiq.changes.service import ChangeFinder
from kubeiq.collectors.models import EvidenceBundle, ProgressEvent, Scope
from kubeiq.collectors.runner import ProgressCallback, collect_evidence
from kubeiq.core.config import Settings
from kubeiq.detectors.containers import unknown_tags
from kubeiq.detectors.correlate import correlate
from kubeiq.detectors.models import Incident
from kubeiq.detectors.registry import run_detectors
from kubeiq.gitops.models import Owner
from kubeiq.intake.match import about
from kubeiq.intake.models import Brief
from kubeiq.logsources.evidence import add_earlier_logs
from kubeiq.memory.service import seen_before
from kubeiq.metrics import evidence as metric_evidence
from kubeiq.metrics.client import MetricsSource
from kubeiq.metrics.tools import MetricTools
from kubeiq.metrics.tools import specs as metric_specs
from kubeiq.registries.lookup import look_up

# Incident id -> the kind of problem; gives what a model may know of the team's runbooks.
Runbooks = Callable[[dict[str, str | None]], Awaitable[dict[str, list[dict[str, Any]]]]]
_ESSENTIAL = {"pods", "workloads"}  # without these a scan cannot say that all is well

_Emit = Callable[[str, Literal["started", "completed", "failed"], str | None], Awaitable[None]]

NO_LLM_NOTE = "KubeiQ could not pin down the cause. An AI model, added in Settings, can look deeper"

NOT_IN_ALERT = (
    "KubeiQ could not pin down the cause. This scan was for an alert about another workload; "
    "investigate again for a deeper look"
)


async def diagnose(
    api: ApiClient,
    scope: Scope,
    settings: Settings,
    llm: LLMClient | None,
    on_progress: ProgressCallback | None = None,
    skip_ai: set[str] | None = None,
    no_llm_note: str = NO_LLM_NOTE,
    changes: ChangeFinder | None = None,
    brief: Brief | None = None,
    memory: bool = False,
    external: Outside | None = None,
    runbooks: Runbooks | None = None,
    about: str | None = None,
    metrics: MetricsSource | None = None,
) -> DiagnosisReport:
    """``skip_ai``: workloads the model has already looked at (Watch asks once per incident).
    ``changes``: finds what changed before each incident; None leaves that out.
    ``brief``: the alerts this scan is for. The model looks only at what they are about.
    ``memory``: tell the model how earlier times of an incident ended.
    ``external``: read-only tools of other systems an admin allowed (ADR 0055), for the model.
    ``runbooks``: finds the team's runbooks for the incidents a model looks at (ADR 0058).
    ``about``: what this run is, for the record of the model's tool calls in Activity. None
    (a caller without a database, a test) records nothing.
    ``metrics``: the cluster's Prometheus-compatible source, when it has one (ADR 0042). The
    rules get a few fixed facts from it and the model a bounded query tool."""
    started = time.monotonic()

    async def emit(
        step: str, status: Literal["started", "completed", "failed"], detail: str | None = None
    ) -> None:
        if on_progress:
            await on_progress(ProgressEvent(step=step, status=status, detail=detail))

    bundle = await collect_evidence(api, scope, on_progress)

    if settings.registry_lookup and (images := unknown_tags(bundle)):
        await emit("registry", "started")
        looked = await look_up(images)
        bundle.nearby_tags = looked.tags
        close = sum(n.tag is not None for n in looked.tags)
        await emit(
            "registry",
            "failed" if looked.failures and not looked.tags else "completed",
            looked.failures[0]
            if looked.failures
            else f"{close or 'No'} close tag{'' if close == 1 else 's'} found",
        )

    await _earlier_logs(bundle, emit)

    if metrics is not None:
        await emit("metrics", "started")
        bundle.metrics = await metric_evidence.gather(metrics, bundle)
        said = len(bundle.metrics)
        await emit(
            "metrics",
            "completed",
            f"{said} finding{'' if said == 1 else 's'} from metrics" if said else "Nothing unusual",
        )

    await emit("detect", "started")
    incidents = correlate(run_detectors(bundle))
    found = len(incidents)
    await emit(
        "detect",
        "completed",
        f"{found} problem{'' if found == 1 else 's'} found" if found else "No problems found",
    )

    changed = await changes.find(api, bundle, incidents) if changes else {}

    # The model reads only what the scan covers: a scan of one namespace never leaves it.
    within = {scope.namespace} if scope.namespace else None
    scoped = ScopedTools(AgentTools(api), within, nodes=True)
    tools: Tools = MetricTools(scoped, metrics, within) if metrics is not None else scoped
    specs = [*TOOL_SPECS, *metric_specs(within)] if metrics is not None else None
    if about:
        tools = AuditedTools(tools, scope.cluster_id, about=about)
    diagnoses: list[Diagnosis | None] = [None] * len(incidents)
    ai_jobs: list[tuple[int, Incident]] = []
    for index, incident in enumerate(incidents):
        if not incident.needs_ai:
            diagnoses[index] = from_rules(incident, bundle)
        elif llm is None:
            diagnoses[index] = from_rules(incident, bundle, note=no_llm_note)
        elif skip_ai and incident.workload in skip_ai:
            diagnoses[index] = from_rules(incident, bundle)
        elif brief and brief.targets and not _wanted(incident, brief):
            diagnoses[index] = from_rules(incident, bundle, note=NOT_IN_ALERT)
        elif len(ai_jobs) >= settings.agent_max_incidents:
            diagnoses[index] = from_rules(
                incident, bundle, note="AI investigation limit reached for this run"
            )
        else:
            ai_jobs.append((index, incident))

    if llm is not None and ai_jobs:
        earlier = (
            await seen_before(scope.cluster_id, [i for _, i in ai_jobs], datetime.now(UTC))
            if memory
            else {}
        )
        guides = (
            await runbooks({i.id: i.root.type for _, i in ai_jobs}) if runbooks is not None else {}
        )
        # Investigate unclear incidents concurrently; each is independent.
        results = await asyncio.gather(
            *(
                _investigate_one(
                    incident,
                    bundle,
                    llm,
                    tools,
                    settings,
                    emit,
                    on_progress,
                    changes.for_model(incident, changed.get(incident.id, [])) if changes else [],
                    brief.alerts if brief else [],
                    earlier.get(incident.id),
                    external,
                    changes.owners.get(incident.id) if changes else None,
                    guides.get(incident.id),
                    specs,
                )
                for _, incident in ai_jobs
            )
        )
        for (index, _), diagnosis in zip(ai_jobs, results, strict=True):
            diagnoses[index] = diagnosis
    for incident, result in zip(incidents, diagnoses, strict=True):
        if result is not None:
            result.changes = changed.get(incident.id)
            result.managed_by = changes.owners.get(incident.id) if changes else None

    return DiagnosisReport(
        cluster_id=scope.cluster_id,
        namespace=scope.namespace,
        # Finding nothing says all is well only when there was something to look at.
        healthy=not incidents and not _ESSENTIAL & {g.collector for g in bundle.gaps},
        diagnoses=[d for d in diagnoses if d is not None],
        gaps=bundle.gaps,
        checked={
            "pods": len(bundle.pods),
            "workloads": len(bundle.workloads),
            "services": len(bundle.services),
            "nodes": len(bundle.nodes),
            "events": len(bundle.events),
            "logs": len(bundle.logs),
        },
        llm_model=_models(diagnoses) or (llm.model if llm else None),
        duration_seconds=round(time.monotonic() - started, 2),
    )


async def _earlier_logs(bundle: EvidenceBundle, emit: _Emit) -> None:
    """Lines from before a restart, or of pods that are gone, when a log source covers the
    cluster (ADR 0056). Without one this does nothing and says nothing."""
    outcome = await add_earlier_logs(bundle)
    if outcome is None:
        return
    if outcome.read:
        detail = (
            f"{outcome.read} earlier log{'' if outcome.read == 1 else 's'} from {outcome.source}"
        )
    else:
        detail = outcome.error or f"{outcome.source} has nothing from before"
    await emit("history", "failed" if outcome.error and not outcome.read else "completed", detail)


def _wanted(incident: Incident, brief: Brief) -> bool:
    return any(about(target, incident.workload, incident.affected) for target in brief.targets)


def _models(diagnoses: list[Diagnosis | None]) -> str:
    """The models that answered: more than one when a fallback stepped in."""
    names = dict.fromkeys(d.model for d in diagnoses if d is not None and d.model)
    return ", ".join(names)[:255]


async def _investigate_one(
    incident: Incident,
    bundle: EvidenceBundle,
    llm: LLMClient,
    tools: Tools,
    settings: Settings,
    emit: _Emit,
    on_progress: ProgressCallback | None,
    changes: list[Change],
    alerts: list[dict[str, str]],
    earlier: dict[str, Any] | None,
    external: Outside | None,
    managed_by: Owner | None = None,
    runbooks: list[dict[str, Any]] | None = None,
    specs: list[dict[str, Any]] | None = None,
) -> Diagnosis:
    name = incident.workload.split("/")[-1]
    await emit("agent", "started", f"{name}: investigating")
    by = AnsweredBy(llm)
    try:
        answer, steps = await investigate(
            incident,
            bundle,
            by,
            tools,
            settings.agent_max_steps,
            on_progress,
            changes,
            alerts,
            earlier,
            managed_by=managed_by,
            outside=external,
            specs=specs,
            **({"runbooks": runbooks} if runbooks else {}),
        )
    except (LLMError, AgentFailedError) as exc:
        logger.warning("AI investigation failed for {}: {}", incident.id, exc)
        await emit("agent", "failed", f"{name}: {exc}")
        return from_rules(incident, bundle, note=f"AI investigation failed: {exc}")
    except Exception:  # one broken reply must not fail the scan: keep the rule result
        logger.exception("AI investigation crashed for {}", incident.id)
        await emit("agent", "failed", f"{name}: the AI reply could not be used")
        return from_rules(
            incident, bundle, note="AI investigation failed: the AI reply could not be used"
        )
    await emit("agent", "completed", f"{name}: {answer.root_cause}")
    return from_agent(incident, bundle, answer, steps, by.model, by.fell_back)
