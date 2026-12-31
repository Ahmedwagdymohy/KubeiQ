"""Which GitOps apps KubeiQ believes (ADR 0050, amended).

Anyone who may write an Application, a Kustomization or a GitRepository in a namespace decides
what it says: the repository, the folder, and the objects it claims. So only apps in the GitOps
tool's own namespaces are believed about what they deliver, and only those can lead KubeiQ to a
Git connection. An admin can change the list for a cluster, for tools installed elsewhere or for
teams that keep their own apps.
"""

import re
from collections.abc import Collection
from datetime import datetime

from pydantic import BaseModel, Field, field_validator
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from kubeiq.db.models import DEFAULT_ORG, GitOpsTrust
from kubeiq.gitops.models import App

DEFAULT_NAMESPACES: tuple[str, ...] = ("argocd", "flux-system")
MAX_NAMESPACES = 30
_NAMESPACE = re.compile(r"[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?")


class TrustIn(BaseModel):
    cluster_id: str = Field(min_length=1, max_length=512)
    namespaces: list[str] = Field(max_length=MAX_NAMESPACES)

    @field_validator("namespaces")
    @classmethod
    def _clean(cls, value: list[str]) -> list[str]:
        cleaned = sorted({v.strip() for v in value if v.strip()})
        for namespace in cleaned:
            if not _NAMESPACE.fullmatch(namespace):
                raise ValueError(f"{namespace!r} is not a namespace")
        return cleaned


class TrustOut(BaseModel):
    cluster_id: str
    namespaces: list[str]
    changed: bool  # an admin set it; otherwise these are the tools' own namespaces


def is_trusted(app: App, namespaces: Collection[str]) -> bool:
    """A Flux app is only as trusted as the source object it reads its repository from."""
    source = app.source.namespace
    return app.namespace in namespaces and (source is None or source in namespaces)


async def namespaces(
    session: AsyncSession, cluster_id: str, org_id: str = DEFAULT_ORG
) -> list[str]:
    row = await session.get(GitOpsTrust, (org_id, cluster_id))
    return list(DEFAULT_NAMESPACES) if row is None else list(row.namespaces or [])


async def listed(session: AsyncSession, org_id: str = DEFAULT_ORG) -> list[TrustOut]:
    query = select(GitOpsTrust).where(GitOpsTrust.org_id == org_id)
    rows = (await session.execute(query.order_by(GitOpsTrust.cluster_id))).scalars()
    return [
        TrustOut(cluster_id=r.cluster_id, namespaces=list(r.namespaces or []), changed=True)
        for r in rows
    ]


async def save(
    session: AsyncSession, body: TrustIn, by: str, now: datetime, org_id: str = DEFAULT_ORG
) -> TrustOut:
    row = await session.get(GitOpsTrust, (org_id, body.cluster_id))
    if row is None:
        row = GitOpsTrust(org_id=org_id, cluster_id=body.cluster_id, updated_by=by)
        session.add(row)
    row.namespaces, row.updated_by, row.updated_at = body.namespaces, by, now
    await session.commit()
    return TrustOut(cluster_id=body.cluster_id, namespaces=body.namespaces, changed=True)
