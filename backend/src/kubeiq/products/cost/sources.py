"""Which services in a cluster Cluster Cost may read prices and GPU use from (ADR 0061, 0066).

KubeiQ suggests what it finds and reads nothing until an admin confirms it. Anyone who may create
a Service or label a pod in some namespace could otherwise pose as OpenCost or as the GPU exporter,
set every price on the page and have the API server fetch pages of pods they choose.
"""

from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from kubeiq.products.cost.opencost import Where
from kubeiq.settings import repository

KEY = "cost.sources"
_NAME = r"^[a-z0-9]([a-z0-9.-]{0,251}[a-z0-9])?$"


class Sources(BaseModel):
    opencost: Where | None = None
    dcgm_namespace: str | None = Field(default=None, max_length=253, pattern=_NAME)


class SourcesIn(Sources):
    cluster_id: str = Field(min_length=1, max_length=512)


async def of(session: AsyncSession, cluster_id: str) -> Sources:
    stored = await repository.get_value(session, KEY) or {}
    try:
        return Sources.model_validate(stored.get(cluster_id) or {})
    except ValueError:
        return Sources()


async def save(session: AsyncSession, cluster_id: str, value: Sources) -> None:
    stored = dict(await repository.get_value(session, KEY) or {})
    stored[cluster_id] = value.model_dump(mode="json")
    await repository.put_value(session, KEY, stored)


async def forget(session: AsyncSession, cluster_ids: set[str]) -> None:
    stored = await repository.get_value(session, KEY) or {}
    if cluster_ids & set(stored):
        kept = {k: v for k, v in stored.items() if k not in cluster_ids}
        await repository.put_value(session, KEY, kept)
