"""The weekly "fix these five" message (ADR 0057): for each cluster the five fixes that close the
most, from its latest scan. Rules only, no model. It goes to the notification channels like every
other message, through the outbox, and only while the rule ``security.digest`` is on.

An admin chooses the day and the hour. The database holds when it is due, as for scheduled scans:
the process that moves the time on writes the messages, so several processes send one.
"""

from datetime import UTC, datetime, timedelta

from loguru import logger
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession

from kubeiq.auth import membership
from kubeiq.auth import repository as auth_repository
from kubeiq.clusters import meta
from kubeiq.clusters.registry import ClusterRegistry
from kubeiq.core.times import UtcDatetime
from kubeiq.db.models import DEFAULT_ORG, SecurityDigest
from kubeiq.db.session import get_sessionmaker
from kubeiq.notifications import outbox
from kubeiq.notifications import service as notifications
from kubeiq.notifications.engine import link
from kubeiq.notifications.models import Alert, RuleId, Rules
from kubeiq.notifications.plain import plain_name
from kubeiq.products.security import acceptances, groups, schedule, service, supply
from kubeiq.products.security.models import Finding
from kubeiq.settings import repository as settings_repository

RULE: RuleId = "security.digest"
FIVE = 5
OLD = timedelta(days=14)  # a scan older than this says little about today


class DigestIn(BaseModel):
    enabled: bool
    weekday: int = Field(default=0, ge=0, le=6)  # 0 is Monday
    hour: int = Field(default=8, ge=0, le=23)
    timezone: str = Field(default="UTC", max_length=64, pattern=r"^[A-Za-z0-9_+/-]+$")

    @field_validator("timezone")
    @classmethod
    def _known(cls, value: str) -> str:
        return schedule.ScheduleIn(mode="weekly", timezone=value).timezone

    def said(self) -> str:
        if not self.enabled:
            return "Off"
        return f"{schedule._DAYS[self.weekday]}s at {self.hour:02}:00 {self.timezone}"


class DigestOut(BaseModel):
    enabled: bool
    weekday: int
    hour: int
    timezone: str
    next_run_at: UtcDatetime | None = None
    last_sent_at: UtcDatetime | None = None
    channels: int = 0  # that are set up and on: without one nothing goes out


def _plan(weekday: int, hour: int, timezone: str) -> schedule.Plan:
    return schedule.Plan(mode="weekly", weekday=weekday, hour=hour, timezone=timezone)


async def _enabled(session: AsyncSession) -> tuple[bool, int]:
    doc = await notifications.load(session)
    channels = sum(1 for c in doc["channels"] if c.get("enabled", True))
    return RULE in Rules(**doc["rules"]).enabled, channels


async def load(session: AsyncSession) -> DigestOut:
    row = await session.get(SecurityDigest, DEFAULT_ORG, populate_existing=True)
    enabled, channels = await _enabled(session)
    if row is None:
        return DigestOut(enabled=enabled, weekday=0, hour=8, timezone="UTC", channels=channels)
    return DigestOut(
        enabled=enabled,
        weekday=row.weekday,
        hour=row.hour,
        timezone=row.timezone,
        next_run_at=row.next_run_at if enabled else None,
        last_sent_at=row.last_sent_at,
        channels=channels,
    )


async def save(session: AsyncSession, body: DigestIn, username: str) -> DigestOut:
    now = datetime.now(UTC)
    row = await session.get(SecurityDigest, DEFAULT_ORG, populate_existing=True)
    if row is None:
        row = SecurityDigest(updated_by=username)
        session.add(row)
    row.weekday, row.hour, row.timezone = body.weekday, body.hour, body.timezone
    row.updated_by, row.updated_at = username, now
    row.next_run_at = schedule.next_run(_plan(body.weekday, body.hour, body.timezone), "", now)
    # On or off is the notification rule, so it shows the same under When to Alert.
    doc = await notifications.load(session)
    rules = Rules(**doc["rules"])
    wanted: list[RuleId] = [r for r in rules.enabled if r != RULE]
    if body.enabled:
        wanted.append(RULE)
    if wanted != rules.enabled:
        rules.enabled = wanted
        doc["rules"] = rules.model_dump()
        await settings_repository.put_value(session, notifications.KEY, doc)
    await session.commit()
    return await load(session)


async def top(session: AsyncSession, cluster_id: str, now: datetime) -> list[groups.FixGroup]:
    """The fixes of the cluster's latest scan, over the whole cluster."""
    scan = await service.latest_completed(session, cluster_id)
    if scan is None or not scan.detailed or now - scan.started_at > OLD:
        return []
    findings = [
        Finding.model_validate(r) for r in await service.items(session, scan.id, "finding", None)
    ]
    vulnerabilities = service.whole_vulnerabilities(
        await service.items(session, scan.id, "vulnerability", None)
    )
    acceptances.mark(await acceptances.active(session, cluster_id, now), findings, vulnerabilities)
    supply.apply_vex(vulnerabilities, await supply.statements(session))
    return groups.build(findings, vulnerabilities)


def message(cluster_id: str, cluster: str, found: list[groups.FixGroup], day: str) -> Alert | None:
    if not found:
        return None
    first = found[:FIVE]
    number = {1: "one", 2: "two", 3: "three", 4: "four", 5: "five"}[len(first)]
    lines = [f"{i}. {plain_name(g.said(), 220)}" for i, g in enumerate(first, 1)]
    if left := len(found) - len(first):
        lines.append(f"And {left} more in Cluster Security")
    return Alert(
        key=f"{RULE}:{cluster_id}:{day}",
        rule=RULE,
        cluster_id=cluster_id,
        cluster=cluster,
        title=f"{cluster}: fix these {number} first"
        if len(first) > 1
        else f"{cluster}: fix this first",
        text="\n".join(lines),
        link=link(f"/security?cluster={cluster_id}#overview"),
    )


async def tick(registry: ClusterRegistry, now: datetime | None = None) -> int:
    """Write this week's messages when they are due. Returns how many."""
    now = now or datetime.now(UTC)
    async with get_sessionmaker()() as session:
        row = await session.get(SecurityDigest, DEFAULT_ORG, populate_existing=True)
        if row is None or row.next_run_at is None or row.next_run_at > now:
            return 0
        due = row.next_run_at
        try:
            following = schedule.next_run(_plan(row.weekday, row.hour, row.timezone), "", now)
        except ValueError:  # the server's time zone data dropped this one
            following = now + timedelta(days=7)
        claimed = await session.execute(
            update(SecurityDigest)
            .where(SecurityDigest.org_id == DEFAULT_ORG, SecurityDigest.next_run_at == due)
            .values(next_run_at=following)
            .execution_options(synchronize_session=False)
        )
        await session.commit()
        if not getattr(claimed, "rowcount", 0):
            return 0  # another process has it
        if not (await _enabled(session))[0]:
            return 0
        wanted = await auth_repository.project_clusters(session)
        wanted -= await membership.hidden(session)
        wanted &= {c.id for c in registry.list_clusters()}
        written = 0
        for cluster_id in sorted(wanted):
            try:
                found = await top(session, cluster_id, now)
                named = (await meta.get(session, cluster_id)).display_name
                name = named or registry.get_cluster(cluster_id).name
                alert = message(cluster_id, name, found, due.date().isoformat())
                if alert is not None and await outbox.put(session, alert, now):
                    written += 1
            except Exception:
                logger.exception("Could not write the security digest of {}", cluster_id)
        await session.execute(
            update(SecurityDigest)
            .where(SecurityDigest.org_id == DEFAULT_ORG)
            .values(last_sent_at=now)
            .execution_options(synchronize_session=False)
        )
        await session.commit()
        return written
