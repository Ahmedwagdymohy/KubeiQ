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
from kubeiq.core.config import get_settings
from kubeiq.db.models import DEFAULT_ORG, AutofixPolicy, AutofixRun, Project
from kubeiq.settings import repository
from kubeiq.settings.service import changes_enabled

KEY = "autofix"
ONCE_IN = timedelta(hours=24)  # the same problem on the same workload is tried once
PAUSE_AFTER = 2  # fixes put back in one project within ONCE_IN
COUNTED = ("running", "applied", "fixed", "reverted", "stuck")  # runs that changed something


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

    A namespace can be in several projects. Then every one of them that names this kind must
    agree: one "ask first" makes it ask, and production needs all of them."""
    if kind not in ALLOWED:
        return None
    rows = await session.execute(
        select(AutofixPolicy, Project)
        .join(Project, Project.id == AutofixPolicy.project_id)
        .where(AutofixPolicy.org_id == DEFAULT_ORG, AutofixPolicy.kind == kind)
        .order_by(Project.created_at)
    )
    found = [(p, project) for p, project in rows.all() if _covers(project, cluster_id, namespace)]
    if not found:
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


async def tried(session: AsyncSession, run: AutofixRun, now: datetime) -> bool:
    """Whether this problem on this workload already had its one try."""
    count = await session.scalar(
        select(func.count())
        .select_from(AutofixRun)
        .where(
            AutofixRun.org_id == DEFAULT_ORG,
            AutofixRun.cluster_id == run.cluster_id,
            AutofixRun.workload == run.workload,
            AutofixRun.problem == run.problem,
            AutofixRun.created_at >= now - ONCE_IN,
        )
    )
    return bool(count)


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
