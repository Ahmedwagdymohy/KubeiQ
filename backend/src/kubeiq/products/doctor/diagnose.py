"""Synchronous diagnosis endpoint. Async investigations with live progress come in Phase 4."""

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from kubeiq.agent.connection import Task
from kubeiq.agent.diagnosis import DiagnosisReport
from kubeiq.agent.routing import get_llm
from kubeiq.agent.service import diagnose
from kubeiq.auth.deps import CurrentUser, check
from kubeiq.changes.service import ChangeFinder
from kubeiq.clusters.base import ClusterNotFoundError
from kubeiq.clusters.registry import ClusterRegistry, get_registry
from kubeiq.collectors.models import Scope
from kubeiq.core.config import Settings, get_settings
from kubeiq.db.session import get_session
from kubeiq.metrics import service as metric_service
from kubeiq.settings.ai import effective_settings

router = APIRouter(prefix="/diagnose", tags=["diagnose"])


@router.post("", response_model=DiagnosisReport)
async def run_diagnosis(
    scope: Scope,
    registry: Annotated[ClusterRegistry, Depends(get_registry)],
    user: CurrentUser,
    settings: Annotated[Settings, Depends(get_settings)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> DiagnosisReport:
    check(user, "investigate", scope.cluster_id, scope.namespace)
    try:
        api = registry.api_client(scope.cluster_id)
    except ClusterNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    llm = await get_llm(session, settings, Task.INVESTIGATION)
    limits = await effective_settings(session, settings)
    return await diagnose(
        api,
        scope,
        limits,
        llm,
        changes=ChangeFinder(scope.cluster_id),
        about=f"diagnosis asked by {user.username}",  # so the model's tool calls are on record
        metrics=await metric_service.source_for(session, registry, scope.cluster_id),
    )
