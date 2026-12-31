"""Finding an investigation for someone: only what their access lets them see. A refusal reads the
same as a made-up id."""

from fastapi import HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from kubeiq.agent.diagnosis import Diagnosis, DiagnosisReport
from kubeiq.auth.access import Access
from kubeiq.auth.deps import Principal
from kubeiq.db.models import Investigation
from kubeiq.investigations import report, repository
from kubeiq.investigations.models import InvestigationDetail
from kubeiq.memory import service as memory
from kubeiq.memory.models import Recall
from kubeiq.runbooks import service as runbooks


def visible(user: Principal, investigation: Investigation) -> bool:
    return user.access.can("investigate", investigation.cluster_id, investigation.namespace)


async def readable(session: AsyncSession, user: Principal, investigation_id: str) -> Investigation:
    investigation = await repository.get(session, investigation_id)
    if investigation is None or not visible(user, investigation):
        raise HTTPException(status_code=404, detail="Investigation not found")
    return investigation


async def detail(
    session: AsyncSession, user: Principal, investigation_id: str
) -> InvestigationDetail:
    investigation = await repository.get(session, investigation_id, with_events=True)
    if investigation is None or not visible(user, investigation):
        raise HTTPException(status_code=404, detail="Investigation not found")
    found = InvestigationDetail.model_validate(investigation)
    if found.report:
        found.memory = await earlier(session, user.access, investigation, found.report.diagnoses)
        found.runbooks = await runbooks.matching(
            session,
            {d.incident_id: d.problem for d in found.report.diagnoses},
            await runbooks.alert_labels(session, investigation.id) if investigation.origin else (),
        )
    return found


async def earlier(
    session: AsyncSession, access: Access, investigation: Investigation, found: list[Diagnosis]
) -> dict[str, Recall]:
    """Team Memory: the times these problems were seen before the scan, by incident."""
    at = report.scan_time(investigation)
    asks = [memory.Ask(d.incident_id, investigation.cluster_id, d.signature, at) for d in found]
    return await memory.recall(session, access, asks)


def find_diagnosis(investigation: Investigation, incident_id: str) -> Diagnosis:
    if investigation.report:
        found = DiagnosisReport.model_validate(investigation.report)
        for diagnosis in found.diagnoses:
            if diagnosis.incident_id == incident_id:
                return diagnosis
    raise HTTPException(status_code=404, detail="Incident not found")
