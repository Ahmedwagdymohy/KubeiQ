"""What this install may use: plan name, limits and feature flags.

The free plan has no limit on users and allows 1 project and 5 clusters (ADR 0038). A license
raises that through a ``PlanSource``, which an extension registers (``core/extensions.py``,
ADR 0020); core itself knows nothing about license keys. Without a source everything here is the
free plan.

Limits stop *adding* only. Nothing that exists is ever removed or switched off by a plan, so code
that enforces a limit asks ``reached`` before adding and never looks at what is already there.
"""

from datetime import date
from typing import Literal, Protocol

from pydantic import BaseModel, ConfigDict
from sqlalchemy.ext.asyncio import AsyncSession

# Where plans are compared and bought. The app links here and nowhere else: the website owns
# prices, checkout and how to reach sales. What each plan includes is in ``auth/plans.py``.
PRICING_URL = "https://kubeiq.wagdy.tech/pricing"
UPGRADE_HINT = f"Compare plans: {PRICING_URL}"

FREE_MAX_USERS: int | None = None  # no cap: colleagues are how a team finds out it works
FREE_MAX_PROJECTS = 1
FREE_MAX_CLUSTERS = 5  # distinct clusters across all projects


class Limits(BaseModel):
    """None means unlimited. Every field must be given, so a forgotten one is an error."""

    model_config = ConfigDict(frozen=True)

    users: int | None
    projects: int | None
    clusters: int | None


FREE_LIMITS = Limits(users=FREE_MAX_USERS, projects=FREE_MAX_PROJECTS, clusters=FREE_MAX_CLUSTERS)


class LicenseInfo(BaseModel):
    """The installed license, as admins see it. Never holds the key itself."""

    model_config = ConfigDict(frozen=True)

    # grace: past its end date, everything still on. expired: back to the free limits.
    # invalid: a saved key that cannot be used; ``notice`` says why.
    state: Literal["active", "grace", "expired", "invalid"]
    source: Literal["settings", "environment"]
    id: str | None = None
    customer: str | None = None
    plan: str | None = None  # what was bought, also after it ended
    issued: date | None = None
    expires: date | None = None  # the last day it is valid
    grace_ends: date | None = None  # the last day before the free limits apply
    key_hint: str | None = None  # last 4 characters
    notice: str | None = None  # something the admin should act on


class Entitlements(BaseModel):
    """What applies right now."""

    model_config = ConfigDict(frozen=True)

    plan: str = "Free"
    limits: Limits = FREE_LIMITS
    features: frozenset[str] = frozenset()
    hint: str = UPGRADE_HINT  # ends every "limit reached" message: how to get more
    license: LicenseInfo | None = None


class PlanSource(Protocol):
    """What an extension implements to raise the plan."""

    @property
    def accepts_keys(self) -> bool:
        """Whether an admin can add a license key in Settings."""
        ...

    async def load(self, session: AsyncSession) -> None:
        """Read the saved license. Called at startup and after settings were reset."""
        ...

    def entitlements(self) -> Entitlements:
        """Called on every check, so an end date takes effect without a restart."""
        ...


_FREE = Entitlements()
_source: PlanSource | None = None


def use(source: PlanSource | None) -> None:
    global _source
    _source = source


async def load(session: AsyncSession) -> None:
    if _source:
        await _source.load(session)


def accepts_keys() -> bool:
    return _source is not None and _source.accepts_keys


def current() -> Entitlements:
    return _source.entitlements() if _source else _FREE


def has_feature(name: str) -> bool:
    """Whether a paid feature is on. Only for features in ``ee/``: nothing in core is gated."""
    return name in current().features


def max_users() -> int | None:
    return current().limits.users


def max_projects() -> int | None:
    return current().limits.projects


def max_clusters() -> int | None:
    return current().limits.clusters


def plan_name() -> str:
    return current().plan


def upgrade_hint() -> str:
    return current().hint


def reached(used: int, most: int | None) -> bool:
    """Whether there is no room for one more."""
    return most is not None and used >= most
