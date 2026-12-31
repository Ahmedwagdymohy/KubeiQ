"""The license in use, and what it allows today.

Nothing about time is stored: every check compares the license's dates with the server's clock, so
an end date needs no restart and a clock that was wrong is harmless once it is set right.
"""

from collections.abc import Callable, Mapping
from datetime import UTC, date, datetime, timedelta
from typing import Literal

from loguru import logger
from sqlalchemy.ext.asyncio import AsyncSession

from kubeiq.auth import plans
from kubeiq.auth.plan import FREE_LIMITS, Entitlements, LicenseInfo, Limits
from kubeiq.core.config import get_settings
from kubeiq.settings import repository
from kubeiq.settings.crypto import SecretError, decrypt, encrypt
from kubeiq_ee.licensing.token import License, LicenseError, clean, decode

GRACE = timedelta(days=14)
# Admins hear about the end this long before it, so a renewal is not a surprise. Not for a license
# that runs a month or two: it would be saying so most of the time.
SOON = timedelta(days=14)
LONG = timedelta(days=60)
# Time zones and small drift: a license issued "tomorrow" is not a clock problem.
CLOCK_TOLERANCE = timedelta(days=1)

Source = Literal["settings", "environment"]


def utc_today() -> date:
    return datetime.now(UTC).date()


def day(value: date) -> str:
    return f"{value.day} {value:%B %Y}"


def _best(licensed: int | None, free: int | None) -> int | None:
    """A license only ever adds: never less than the free plan."""
    return None if licensed is None or free is None else max(licensed, free)


class LicenseManager:
    """The ``PlanSource`` of the core (auth/plan.py)."""

    def __init__(self, trusted: Mapping[str, str], today: Callable[[], date] = utc_today) -> None:
        self._trusted = trusted
        self._today = today
        self._clear()

    def _clear(self) -> None:
        self._license: License | None = None
        self._problem: str | None = None
        self._source: Source = "settings"
        self._key_hint: str | None = None

    # PlanSource

    @property
    def accepts_keys(self) -> bool:
        return bool(self._trusted)

    async def load(self, session: AsyncSession) -> None:
        """The key saved in Settings, or else the one in the environment. A key that cannot be
        used never stops KubeiQ from starting: the free plan applies and Settings says why."""
        self._clear()
        saved = (await repository.get_value(session, repository.LICENSE_KEY) or {}).get("key")
        env = get_settings().license_key
        try:
            if saved:
                self._use(decrypt(saved), "settings")
            elif env and env.get_secret_value().strip():
                self._use(env.get_secret_value(), "environment")
        except (LicenseError, SecretError) as exc:
            self._problem = str(exc)
            logger.warning("The license key cannot be used: {}", exc)

    def entitlements(self) -> Entitlements:
        found = self._license
        if found is None:
            if self._problem is None:
                return Entitlements()
            return Entitlements(license=self._info("invalid", self._problem))
        today, name = self._today(), found.plan.capitalize()
        if today > found.expires + GRACE:
            notice = (
                f"The {name} license ended on {day(found.expires)}, so the Free limits apply. "
                "Everything you have keeps working; only adding more than Free allows is refused. "
                f"This server's clock says {day(today)}"
            )
            return Entitlements(
                hint=(
                    f"The {name} license ended on {day(found.expires)}. "
                    "Add a new key under Settings, License"
                ),
                license=self._info("expired", notice),
            )
        state: Literal["active", "grace"] = "active"
        warning = None
        if today > found.expires:
            state = "grace"
            warning = (
                f"The {name} license ended on {day(found.expires)}. Everything stays on until "
                f"{day(found.expires + GRACE)}; after that the Free limits apply to adding more. "
                "Nothing is deleted"
            )
        elif today + CLOCK_TOLERANCE < found.issued:
            # The signature proves the license exists, so it is the clock that is wrong.
            warning = (
                f"This server's clock says {day(today)}, which is before this license was issued "
                f"({day(found.issued)}). Set the clock: sign-ins, alerts and the license's end "
                "date depend on it"
            )
        elif found.expires - today <= SOON and found.expires - found.issued > LONG:
            warning = (
                f"The {name} license ends on {day(found.expires)}. Add the new key under "
                f"Settings, License when you have it. Everything stays on until "
                f"{day(found.expires + GRACE)}"
            )
        return Entitlements(
            plan=name,
            limits=Limits(
                users=_best(found.limits.users, FREE_LIMITS.users),
                projects=_best(found.limits.projects, FREE_LIMITS.projects),
                clusters=_best(found.limits.clusters, FREE_LIMITS.clusters),
            ),
            # What the plan includes today (auth/plans.py), and whatever this deal added to it.
            features=plans.flags(found.plan) | frozenset(found.features),
            hint="Need more? Ask for a larger license and add its key under Settings, License",
            license=self._info(state, warning),
        )

    # Used by the routes

    async def save(self, session: AsyncSession, token: str) -> License:
        """Check a pasted key and keep it, encrypted. LicenseError leaves the current one alone."""
        token = clean(token)
        found = decode(token, self._trusted)
        today = self._today()
        if today > found.expires + GRACE:
            raise LicenseError(
                f"This license ended on {day(found.expires)}. This server's clock says "
                f"{day(today)}. If the clock is right, ask for a new license key"
            )
        await repository.put_value(session, repository.LICENSE_KEY, {"key": encrypt(token)})
        await self.load(session)
        return found

    async def remove(self, session: AsyncSession) -> None:
        await repository.put_value(session, repository.LICENSE_KEY, {})
        await self.load(session)

    def _use(self, token: str, source: Source) -> None:
        self._source = source
        self._key_hint = clean(token)[-4:]
        self._license = decode(token, self._trusted)

    def _info(
        self, state: Literal["active", "grace", "expired", "invalid"], notice: str | None
    ) -> LicenseInfo:
        found = self._license
        info = LicenseInfo(state=state, source=self._source, key_hint=self._key_hint, notice=notice)
        if found is None:
            return info
        return info.model_copy(
            update={
                "id": found.id,
                "customer": found.customer,
                "plan": found.plan.capitalize(),
                "issued": found.issued,
                "expires": found.expires,
                "grace_ends": found.expires + GRACE,
            }
        )
