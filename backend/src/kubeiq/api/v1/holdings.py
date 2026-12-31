"""Before KubeiQ loses the right or the way to change a cluster, it gives back what it holds there
(ADRs 0063 and 0065): sleeping namespaces are woken, watched changes are settled. Used where
cluster changes are turned off and where a cluster is removed."""

from fastapi import HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from kubeiq.core import products

SHOWN = 5


def said(found: list[products.Holding]) -> str:
    what = "; ".join(h.what for h in found[:SHOWN])
    more = f" and {len(found) - SHOWN} more" if len(found) > SHOWN else ""
    return f"KubeiQ could not give back what it holds: {what}{more}."


async def give_back(
    session: AsyncSession, cluster_ids: set[str] | None, by: str, force: bool
) -> list[str]:
    """Have every product give back what it holds in these clusters (None: in all). What is
    still held afterwards refuses the caller's action unless it is forced. Returns the commands
    that restore by hand what was left, for the activity log."""
    left = await products.release(session, cluster_ids, by)
    # Asked again after the release: a loop or a person may have acted in between, and nothing
    # is turned off or deleted over something KubeiQ holds (again).
    left = left or await products.held(session, cluster_ids)
    commands = [command for h in left for command in h.restore]
    if left and not force:
        by_hand = "; ".join(commands[:SHOWN])
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            f"{said(left)} Nothing was turned off or removed. Fix the cluster's connection and "
            f"try again, or go on anyway and restore it by hand: {by_hand}",
        )
    return commands
