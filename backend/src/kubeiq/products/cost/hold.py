"""What Cluster Cost holds in clusters, and giving it back (ADRs 0063 and 0065).

KubeiQ holds something when it changed a cluster and means to change it back: a namespace it
scaled to zero, a right-sizing change it watches. Before KubeiQ loses the right or the way to
write to a cluster (cluster changes are turned off, the cluster is removed), the platform asks
here to give it all back; what cannot be given back is named, with the commands to do it by hand.
"""

from loguru import logger
from sqlalchemy.ext.asyncio import AsyncSession

from kubeiq.clusters.registry import get_registry
from kubeiq.core.products import Holding
from kubeiq.products.cost import apply, sleep


async def held(session: AsyncSession, cluster_ids: set[str] | None) -> list[Holding]:
    return [
        *await sleep.holding(session, cluster_ids),
        *await apply.holding(session, cluster_ids),
    ]


async def release(session: AsyncSession, cluster_ids: set[str] | None, by: str) -> list[Holding]:
    registry = get_registry()
    return [
        *await sleep.release(session, registry, cluster_ids, by),
        *await apply.release(session, registry, cluster_ids, by),
    ]


async def warn_when_off(session: AsyncSession) -> None:
    """KubeiQ starts without Cluster Cost (``KUBEIQ_PRODUCTS``) while it still holds something:
    nothing will wake or watch it. Said loudly, with the way out."""
    found = await held(session, None)
    if not found:
        return
    logger.warning(
        "Cluster Cost is turned off, and it still holds {} things in your clusters that it "
        "will not give back while it is off. Turn it on again (KUBEIQ_PRODUCTS), or restore "
        "them by hand:",
        len(found),
    )
    for h in found:
        logger.warning("  {} ({}): {}", h.what, h.cluster_id, "; ".join(h.restore) or "-")
