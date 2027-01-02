"""The switches of automatic fixes: the setting, what each project allows, and the limits.

Everything that decides whether KubeiQ may act on its own is in this file, so that it can be read
in one sitting (ADR 0070, "Who turns it on" and "Limits and stopping").
"""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from kubeiq.auth import repository as auth_repository
from kubeiq.autofix.models import ALLOWED, AutofixSettings, Counts, PolicyIn
from kubeiq.core import products
from kubeiq.core.config import get_settings
from kubeiq.db.models import (
    DEFAULT_ORG,
    AutofixPolicy,
    AutofixRun,
    CostChange,
    CostSleep,
    Project,
)
from kubeiq.detectors.changes import Change, SetResource, Target
from kubeiq.detectors.commands import MIN_MEMORY_MI, format_memory, to_mebibytes
from kubeiq.settings import repository
from kubeiq.settings.service import changes_enabled

KEY = "autofix"
ONCE_IN = timedelta(hours=24)  # the same problem on the same workload is tried once
PAUSE_AFTER = 2  # fixes put back in one project within ONCE_IN
COUNTED = ("running", "applied", "fixed", "reverted", "stuck")  # runs that changed something
# A run that gave up because the object kept changing under it ("retry") changed nothing and
# decided nothing, so it is not the problem's one try. It may happen this often in ONCE_IN.
RETRIES = 3


async def load(session: AsyncSession) -> AutofixSettings:
    return AutofixSettings(**(await repository.get_value(session, KEY) or {}))


async def save(session: AsyncSession, settings: AutofixSettings) -> None:
    await repository.put_value(session, KEY, settings.model_dump())


def allowed() -> bool:
    """False when the environment forbids it (KUBEIQ_AUTOFIX=false), whatever is saved."""
    return get_settings().autofix


async def is_on(session: AsyncSession) -> bool:
    """All three: the environment allows it, cluster changes are on, and so is this switch."""
    return allowed() and await changes_enabled(session) and (await load(session)).enabled


@dataclass(frozen=True)
class Rule:
    """What applies to one change in one namespace."""

    project_id: str
    project: str
    mode: str  # "auto" or "approval"
    production: bool


def _covers(project: Project, cluster_id: str, namespace: str) -> bool:
    for scope in auth_repository.scopes_of(project):
        if scope.get("cluster_id") == cluster_id:
            names = scope.get("namespaces") or []
            if not names or namespace in names:
                return True
    return False


async def rule_for(
    session: AsyncSession, cluster_id: str, namespace: str, kind: str
) -> Rule | None:
    """The rule for this kind of fix here, or None when no project allows it.

    A namespace can be in several projects. Then the most careful of them wins: one project
    that does not allow this kind here turns it off, one "ask first" makes it ask, and production
    needs all of them. So a project that covers a whole cluster cannot turn fixes on in a
    namespace that another project also holds."""
    if kind not in ALLOWED:
        return None
    rows = await session.execute(
        select(AutofixPolicy, Project)
        .join(Project, Project.id == AutofixPolicy.project_id)
        .where(
            AutofixPolicy.org_id == DEFAULT_ORG,
            Project.org_id == DEFAULT_ORG,
            AutofixPolicy.kind == kind,
        )
        .order_by(Project.created_at)
    )
    found = [(p, project) for p, project in rows.all() if _covers(project, cluster_id, namespace)]
    if not found:
        return None
    holders = await session.scalars(select(Project).where(Project.org_id == DEFAULT_ORG))
    allowing = {project.id for _, project in found}
    if any(p.id not in allowing and _covers(p, cluster_id, namespace) for p in holders.all()):
        return None
    first = found[0][1]
    return Rule(
        project_id=first.id,
        project=first.name,
        mode="auto" if all(p.mode == "auto" for p, _ in found) else "approval",
        production=all(p.production for p, _ in found),
    )


async def policies(session: AsyncSession) -> list[AutofixPolicy]:
    rows = await session.scalars(
        select(AutofixPolicy)
        .where(AutofixPolicy.org_id == DEFAULT_ORG)
        .order_by(AutofixPolicy.project_id, AutofixPolicy.kind)
    )
    return list(rows.all())


async def set_policies(
    session: AsyncSession, project_id: str, wanted: list[PolicyIn], by: str
) -> list[str]:
    """Replace what a project allows. Returns what changed, in words, for the activity log."""
    old = {
        p.kind: p
        for p in await session.scalars(
            select(AutofixPolicy).where(
                AutofixPolicy.org_id == DEFAULT_ORG, AutofixPolicy.project_id == project_id
            )
        )
    }
    new = {p.kind: p for p in wanted}
    said: list[str] = []
    for kind in sorted(old.keys() - new.keys()):
        said.append(f"{ALLOWED.get(kind, (kind,))[0]}: off")
    await session.execute(
        delete(AutofixPolicy).where(
            AutofixPolicy.org_id == DEFAULT_ORG,
            AutofixPolicy.project_id == project_id,
            AutofixPolicy.kind.not_in(list(new)),
        )
    )
    for kind, item in sorted(new.items()):
        row = old.get(kind)
        if row is not None and (row.mode, row.production) == (item.mode, item.production):
            continue
        words = "applies" if item.mode == "auto" else "asks first"
        said.append(
            f"{ALLOWED[kind][0]}: {words}{', also on production' if item.production else ''}"
        )
        if row is None:
            row = AutofixPolicy(project_id=project_id, kind=kind, set_by=by)
            session.add(row)
        row.mode, row.production, row.set_by = item.mode, item.production, by
        row.set_at = datetime.now(UTC)
    await session.commit()
    return said


async def ceiling(
    session: AsyncSession, cluster_id: str, workload: str, change: Change
) -> str | None:
    """Why a memory limit may not be raised to this value on its own, or None.

    Doubling has no end of its own: a leak would be fed until the node is full. So the limit
    stops at a multiple of the one KubeiQ found the first time it fixed this container, and at an
    absolute amount, both set by an admin."""
    if not isinstance(change, SetResource):
        return None
    wanted, now = to_mebibytes(change.value), to_mebibytes(change.was)
    if wanted is None or now is None:
        return "KubeiQ could not read the memory amounts of this fix"
    settings = await load(session)
    if wanted > settings.memory_max_mi:
        return (
            f"{change.value} is above {format_memory(settings.memory_max_mi)}, the most an "
            "automatic fix may set"
        )
    rows = await session.scalars(
        select(AutofixRun.change)
        .where(
            AutofixRun.org_id == DEFAULT_ORG,
            AutofixRun.cluster_id == cluster_id,
            AutofixRun.workload == workload,
            AutofixRun.kind == "resource",
            AutofixRun.status.in_(COUNTED),
            AutofixRun.change.is_not(None),
        )
        .order_by(AutofixRun.created_at)
    )
    first = now
    for stored in rows.all():
        try:
            earlier = SetResource.model_validate_json(stored or "")
        except ValueError:
            continue
        if earlier.container == change.container and (was := to_mebibytes(earlier.was)):
            first = was
            break
    # The smallest step of a fix (256Mi, `raised_memory`) is always within reach: a limit of
    # 16Mi would otherwise be refused every day for a step that is small by any measure.
    if wanted > max(first * settings.memory_times, MIN_MEMORY_MI):
        return (
            f"{change.value} is more than {settings.memory_times} times the {format_memory(first)} "
            "this container had before KubeiQ first raised it. A person should look at why it "
            "needs so much"
        )
    return None


async def tried(session: AsyncSession, run: AutofixRun, now: datetime) -> bool:
    """Whether this problem on this workload already had its one try."""
    rows = await session.scalars(
        select(AutofixRun.status).where(
            AutofixRun.org_id == DEFAULT_ORG,
            AutofixRun.cluster_id == run.cluster_id,
            AutofixRun.workload == run.workload,
            AutofixRun.problem == run.problem,
            AutofixRun.created_at >= now - ONCE_IN,
        )
    )
    found = list(rows.all())
    return any(status != "retry" for status in found) or len(found) >= RETRIES


async def elsewhere(session: AsyncSession, cluster_id: str, target: Target) -> str | None:
    """Why another part of KubeiQ is in charge of this object right now, or None. Two of them
    changing one workload would each take the other's change for a person's, and the value it
    had before the first would be lost."""
    if not products.is_on("cost"):
        return None  # nothing follows these rows then
    asleep = await session.scalar(
        select(CostSleep.id).where(
            CostSleep.org_id == DEFAULT_ORG,
            CostSleep.cluster_id == cluster_id,
            CostSleep.namespace == target.namespace,
            CostSleep.state != "awake",
        )
    )
    if asleep:
        return "KubeiQ holds the namespace asleep"
    sized = await session.scalar(
        select(CostChange.id).where(
            CostChange.org_id == DEFAULT_ORG,
            CostChange.cluster_id == cluster_id,
            CostChange.namespace == target.namespace,
            CostChange.kind == target.kind,
            CostChange.name == target.name,
            CostChange.status.in_(("applying", "applied")),
        )
    )
    return "KubeiQ is still watching a right-sizing change of it" if sized else None


async def room(session: AsyncSession, cluster_id: str, now: datetime) -> bool:
    """Whether the rate limits leave room for one more fix on this cluster."""
    settings = await load(session)
    recent = (
        select(func.count())
        .select_from(AutofixRun)
        .where(
            AutofixRun.org_id == DEFAULT_ORG,
            AutofixRun.status.in_((*COUNTED, "pending")),
            AutofixRun.created_at >= now - timedelta(hours=1),
        )
    )
    if int(await session.scalar(recent) or 0) >= settings.per_hour:
        return False
    here = await session.scalar(recent.where(AutofixRun.cluster_id == cluster_id))
    return int(here or 0) < settings.per_cluster_per_hour


async def pause(session: AsyncSession, project_id: str, why: str) -> None:
    settings = await load(session)
    settings.paused[project_id] = why
    await save(session, settings)


async def resume(session: AsyncSession, project_id: str) -> bool:
    settings = await load(session)
    if settings.paused.pop(project_id, None) is None:
        return False
    await save(session, settings)
    return True


async def put_back_lately(session: AsyncSession, project_id: str, now: datetime) -> int:
    count = await session.scalar(
        select(func.count())
        .select_from(AutofixRun)
        .where(
            AutofixRun.org_id == DEFAULT_ORG,
            AutofixRun.project_id == project_id,
            AutofixRun.status.in_(("reverted", "stuck")),
            AutofixRun.finished_at >= now - ONCE_IN,
        )
    )
    return int(count or 0)


async def counts(session: AsyncSession, now: datetime, days: int = 30) -> Counts:
    rows = await session.execute(
        select(AutofixRun.status, func.count())
        .where(
            AutofixRun.org_id == DEFAULT_ORG, AutofixRun.created_at >= now - timedelta(days=days)
        )
        .group_by(AutofixRun.status)
    )
    known = Counts.model_fields.keys()
    return Counts(**{status: n for status, n in rows.all() if status in known})
