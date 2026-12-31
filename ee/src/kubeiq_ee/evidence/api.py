"""Settings, Compliance evidence: what a pack would hold, and the pack itself. Admins only.

Looking is free of the license check, so someone deciding whether to buy sees what they would
get for their own clusters. Exporting needs the feature.
"""

from datetime import UTC, datetime, timedelta
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from kubeiq import __version__
from kubeiq.auth import plan
from kubeiq.auth import repository as audit
from kubeiq.auth.deps import AdminUser
from kubeiq.db.session import get_session
from kubeiq_ee.evidence import collect, pack
from kubeiq_ee.evidence.mapping import DISCLAIMER, FRAMEWORKS, Framework

FEATURE = "evidence-packs"
SessionDep = Annotated[AsyncSession, Depends(get_session)]
Days = Annotated[int, Query(ge=1, le=366)]


class RequirementOut(BaseModel):
    article: str
    title: str
    coverage: pack.Coverage
    evidence: list[str]
    note: str


class FrameworkOut(BaseModel):
    id: Framework
    name: str
    requirements: list[RequirementOut]


class EvidenceOut(BaseModel):
    licensed: bool
    disclaimer: str
    frameworks: list[FrameworkOut]


def build_router() -> APIRouter:
    router = APIRouter(prefix="/compliance/evidence", tags=["compliance"])

    @router.get("", response_model=EvidenceOut)
    async def overview(session: SessionDep, admin: AdminUser, days: Days = 90) -> EvidenceOut:
        until = datetime.now(UTC)
        blocks = await collect.everything(session, until - timedelta(days=days), until)
        frameworks = []
        for framework, name in FRAMEWORKS.items():
            built = pack.build(
                framework,
                blocks,
                since=until - timedelta(days=days),
                until=until,
                by=admin.username,
                version=__version__,
            )
            frameworks.append(
                FrameworkOut(
                    id=framework,
                    name=name,
                    requirements=[
                        RequirementOut(
                            article=m.requirement.article,
                            title=m.requirement.title,
                            coverage=m.coverage,
                            evidence=[e.title for e in m.evidence if e.found],
                            note=m.requirement.note,
                        )
                        for m in built.requirements
                    ],
                )
            )
        return EvidenceOut(
            licensed=plan.has_feature(FEATURE), disclaimer=DISCLAIMER, frameworks=frameworks
        )

    @router.get("/export")
    async def export(
        session: SessionDep, admin: AdminUser, framework: Framework, days: Days = 90
    ) -> Response:
        if not plan.has_feature(FEATURE):
            raise HTTPException(
                status.HTTP_402_PAYMENT_REQUIRED,
                f"Evidence packs are not in the {plan.plan_name()} plan. {plan.upgrade_hint()}",
            )
        until = datetime.now(UTC)
        since = until - timedelta(days=days)
        blocks = await collect.everything(session, since, until)
        built = pack.build(
            framework, blocks, since=since, until=until, by=admin.username, version=__version__
        )
        data = pack.archive(built)
        await audit.record(
            session,
            admin.username,
            "compliance.evidence.export",
            target=framework,
            detail=f"The last {days} days",
        )
        await session.commit()
        name = f"kubeiq-evidence-{framework}-{until:%Y%m%d}.zip"
        return Response(
            data,
            media_type="application/zip",
            headers={"Content-Disposition": f'attachment; filename="{name}"'},
        )

    return router
