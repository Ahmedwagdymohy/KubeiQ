"""Which products this KubeiQ runs (``KUBEIQ_PRODUCTS``, ADR 0037).

Platform code asks here before it starts work for a product or links to its page. It never imports
one: ``main.py`` reads the settings and says what is on, the registry (``products/registry.py``)
knows what each product brings.
"""

from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass, field
from typing import Literal, get_args

from sqlalchemy.ext.asyncio import AsyncSession

# Also the first part of the product's address: /doctor in the app, and its page is gone with it.
ProductId = Literal["doctor", "map", "manager", "security", "cost", "upgrades"]
IDS: tuple[ProductId, ...] = get_args(ProductId)

# Deletes what a product keeps about clusters that were removed.
Forget = Callable[[AsyncSession, set[str]], Awaitable[None]]


@dataclass(frozen=True)
class Holding:
    """Something a product changed in a cluster and means to change back: a namespace it scaled
    to zero, a change it is watching. ``restore``: the commands that do it by hand."""

    product: str
    cluster_id: str
    what: str
    restore: list[str] = field(default_factory=list)


# What a product holds now, in these clusters or (None) everywhere.
Held = Callable[[AsyncSession, set[str] | None], Awaitable[list[Holding]]]
# Give it all back before KubeiQ stops making changes there. Returns what it could not.
Release = Callable[[AsyncSession, set[str] | None, str], Awaitable[list[Holding]]]

_on: tuple[ProductId, ...] = IDS
_forget: tuple[Forget, ...] = ()
_held: tuple[Held, ...] = ()
_release: tuple[Release, ...] = ()


def parse(value: str) -> list[ProductId]:
    """A comma-separated list of ids, in our own order. Nothing means all of them."""
    named = {part.strip().lower() for part in value.split(",")} - {""}
    if unknown := sorted(named.difference(IDS)):
        raise ValueError(
            f"KUBEIQ_PRODUCTS has unknown products: {', '.join(unknown)}. Valid ones are "
            f"{', '.join(IDS)}. Leave it empty to turn on all of them"
        )
    return [i for i in IDS if not named or i in named]


def use(
    on: Iterable[ProductId],
    forget: Iterable[Forget] = (),
    held: Iterable[Held] = (),
    release: Iterable[Release] = (),
) -> None:
    """Called once, when the app is created."""
    global _on, _forget, _held, _release
    _on, _forget, _held, _release = tuple(on), tuple(forget), tuple(held), tuple(release)


def enabled() -> list[ProductId]:
    return list(_on)


def is_on(product: ProductId) -> bool:
    return product in _on


def page(path: str) -> str:
    """The address in the app, or Overview when the page belongs to a product that is off."""
    first = path.lstrip("/").partition("?")[0].partition("#")[0].partition("/")[0]
    return "/" if first in IDS and first not in _on else path


async def forget_clusters(session: AsyncSession, cluster_ids: set[str]) -> None:
    """Every product's data goes, also of the ones that are off now."""
    for forget in _forget:
        await forget(session, cluster_ids)


async def held(session: AsyncSession, cluster_ids: set[str] | None = None) -> list[Holding]:
    """What the products hold in clusters right now, also the ones that are off."""
    return [h for ask in _held for h in await ask(session, cluster_ids)]


async def release(session: AsyncSession, cluster_ids: set[str] | None, by: str) -> list[Holding]:
    """Have every product give back what it holds. Returns what is still held."""
    return [h for ask in _release for h in await ask(session, cluster_ids, by)]
