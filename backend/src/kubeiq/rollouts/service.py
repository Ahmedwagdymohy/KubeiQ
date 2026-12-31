"""Deployment verification (ADR 0052).

Watch already scans every cluster and writes each rollout into the change journal. After a scan
this module opens a check for every new rollout of a workload and judges the open ones with what
the same scan found: rules only, no model, no extra reads except the workload's own status.

- regressed: the workload has a problem now that it did not have before the rollout
- healthy: every pod runs the new version and nothing failed for ``HEALTHY_AFTER``
- inconclusive: KubeiQ cannot tell, and says why. A rollout first seen long after it happened is
  one of these at once: KubeiQ does not judge time it did not watch

A verdict goes to the notification channels that ask for it, and as one comment to the pull
request the rollout came from, when a Git connection that may write covers the repository.
Nothing here changes a cluster, and nothing here raises into Watch.
"""

import asyncio
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

from kubernetes.client import ApiClient
from kubernetes.client.exceptions import ApiException
from loguru import logger
from sqlalchemy import delete, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from kubeiq.agent.diagnosis import Diagnosis, DiagnosisReport
from kubeiq.auth import repository as audit
from kubeiq.auth.access import Permission
from kubeiq.changes import journal
from kubeiq.changes.cluster import tool as tool_of
from kubeiq.changes.models import Change
from kubeiq.core import products
from kubeiq.db.models import DEFAULT_ORG, AutofixRun, CostChange, RolloutCheck, WatchIncident
from kubeiq.detectors.changes import WORKLOADS, Target
from kubeiq.fixes import live, plan, verify
from kubeiq.git import connections, repos
from kubeiq.git import service as git
from kubeiq.git import text as hosted
from kubeiq.git.models import GitError
from kubeiq.gitops import correlate
from kubeiq.gitops import service as gitops
from kubeiq.notifications import outbox
from kubeiq.notifications.engine import link
from kubeiq.notifications.models import Alert
from kubeiq.rollouts.models import RolloutOut
from kubeiq.security.redaction import redact

SETTLE = timedelta(seconds=90)  # a problem seen sooner may be the rollout itself in progress
HEALTHY_AFTER = timedelta(minutes=10)
GIVE_UP = timedelta(minutes=30)
LOOK_BACK = timedelta(hours=2)  # how old a rollout may be when Watch first sees it
KEEP = timedelta(days=30)
MAX_NEW = 50  # per scan
LATE = timedelta(minutes=10)  # first seen later than this (two scans): KubeiQ was not watching
NOT_WATCHING = "KubeiQ was not watching when this rolled out"
LOOKUP_SECONDS = 20.0  # per scan, for the commits and pull requests behind all its rollouts
COMMENT = "git.comment"
_ESSENTIAL = {"pods", "workloads", "events"}
# Rollouts a scan saw in time and left for a later one (``MAX_NEW``), by organisation, cluster,
# workload and time. Those were watched: only a rollout no scan saw in time is "not watching".
# Kept in this process, so a restart or a second KubeiQ process does not know them.
_waiting: set[tuple[str, str, str, datetime]] = set()
MAX_WAITING = 5000
MAX_MASKED = 8192  # of one text: masking takes long on a very long one, and cannot be stopped


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def to_out(row: RolloutCheck) -> RolloutOut:
    change = Change.model_validate(row.change)
    return RolloutOut(
        id=row.id,
        cluster_id=row.cluster_id,
        namespace=row.namespace,
        workload=row.workload,
        at=row.at,
        verdict=row.verdict,
        detail=row.detail,
        title=change.title,
        details=change.details,
        via=change.via,
        source=change.source,
        decided_at=row.decided_at,
    )


def _target(ref: str) -> Target | None:
    parts = ref.split("/")
    if len(parts) != 3 or parts[0] not in WORKLOADS:
        return None
    return Target(kind=parts[0], namespace=parts[1], name=parts[2])


async def _delivered(
    session: AsyncSession, api: ApiClient, cluster_id: str, change: Change, org_id: str
) -> None:
    """Add the GitOps app, commit and pull request behind a rollout. Best effort."""
    target = _target(change.ref)
    if target is None:
        return
    try:
        state = await gitops.state_of(cluster_id, api, org_id=org_id)
        app = gitops.delivering(state, target.kind, target.namespace, target.name)
        if app is None:
            return
        correlate.attach(app, [change])
        await git.enrich(session, cluster_id, app, [change], org_id=org_id)
    except Exception as exc:
        logger.debug("Rollout {}: source not found: {}", change.ref, type(exc).__name__)


def late_after(interval: timedelta) -> timedelta:
    """How long after a rollout its first sighting still counts as watching it: two scans."""
    return min(2 * interval, GIVE_UP)


def _seen(row: RolloutCheck) -> datetime:
    """When KubeiQ started watching this rollout: nothing before it counts as observed."""
    return max(_aware(row.at), _aware(row.created_at or row.at))


async def begin(
    session: AsyncSession,
    cluster_id: str,
    now: datetime,
    late: timedelta = LATE,
    org_id: str = DEFAULT_ORG,
) -> list[RolloutCheck]:
    """Open a check for every rollout the journal holds that has none yet. No call leaves
    KubeiQ here: where a rollout came from is looked up afterwards (``fill``)."""
    found = await journal.entries(session, cluster_id, now - LOOK_BACK)
    for old in [key for key in _waiting if now - key[3] > LOOK_BACK]:
        _waiting.discard(old)
    rollouts = []
    for entry in found:
        if entry.change.kind == "rollout" and _target(entry.change.ref):
            # The journal keeps who wrote a change beside it, not in it.
            entry.change.via = entry.change.via or tool_of(entry.manager)
            rollouts.append(entry.change)
    if not rollouts:
        return []
    rows = await session.scalars(
        select(RolloutCheck).where(
            RolloutCheck.org_id == org_id,
            RolloutCheck.cluster_id == cluster_id,
            RolloutCheck.at >= now - LOOK_BACK - timedelta(minutes=1),
        )
    )
    known = {(r.workload, _aware(r.at)) for r in rows.all()}
    # Incidents that were open when a rollout happened: still open, or ended since (a rollout
    # that fixes a workload is often first seen by the scan that also sees it healthy).
    incidents = (
        await session.scalars(
            select(WatchIncident).where(
                WatchIncident.org_id == org_id,
                WatchIncident.cluster_id == cluster_id,
                or_(WatchIncident.status == "open", WatchIncident.resolved_at >= now - LOOK_BACK),
            )
        )
    ).all()

    def failing_at(ref: str, when: datetime) -> bool:
        return any(
            i.workload == ref
            and _aware(i.first_seen) <= when
            and (i.resolved_at is None or _aware(i.resolved_at) >= when)
            for i in incidents
        )

    opened: list[RolloutCheck] = []
    watching = 0
    # Oldest first, so that a newer rollout of the same workload replaces the older check, and
    # so that with more than MAX_NEW at once the rest wait for the next scan, none is dropped.
    for change in sorted(rollouts, key=lambda c: c.at):
        at = _aware(change.at)
        if (change.ref, at) in known or change.namespace is None:
            continue
        # A new cluster, Watch just turned on, or KubeiQ was down: what happened to the workload
        # between the rollout and now was not seen, so nothing is concluded from how it is now.
        # A rollout that an earlier scan saw in time and left waiting was seen.
        waited = (org_id, cluster_id, change.ref, at)
        missed = now - at > late and waited not in _waiting
        if not missed:
            if watching >= MAX_NEW:
                if len(_waiting) < MAX_WAITING:
                    _waiting.add(waited)
                continue
            watching += 1
            _waiting.discard(waited)
        known.add((change.ref, at))
        row = RolloutCheck(
            org_id=org_id,
            cluster_id=cluster_id,
            namespace=change.namespace,
            workload=change.ref,
            at=at,
            verdict="inconclusive" if missed else "watching",
            detail=NOT_WATCHING if missed else None,
            decided_at=now if missed else None,
            change=change.model_dump(mode="json"),
            failing_before=failing_at(change.ref, at),
            created_at=now,
        )
        session.add(row)
        opened.append(row)
    if opened:
        await session.flush()
    return opened


def _unknown_source(change: Change) -> bool:
    source = change.source
    return source is None or bool(source.commit and source.repo and not source.commit_title)


async def fill(
    api: ApiClient,
    cluster_id: str,
    first: list[str],
    now: datetime,
    org_id: str = DEFAULT_ORG,
) -> None:
    """Look up the app, commit and pull request of the rollouts that lack them: those decided
    in this scan (``first``, by id), then the ones still watched. All of it within
    ``LOOKUP_SECONDS``; what is left waits for the next scan. Never raises."""
    from kubeiq.db.session import get_sessionmaker

    loop = asyncio.get_running_loop()
    deadline = loop.time() + LOOKUP_SECONDS
    try:
        # A session of its own: a lookup cut short must not break the one that holds verdicts.
        async with get_sessionmaker()() as session:
            rows = list(
                (
                    await session.scalars(
                        select(RolloutCheck)
                        .where(
                            RolloutCheck.org_id == org_id,
                            RolloutCheck.cluster_id == cluster_id,
                            RolloutCheck.at >= now - LOOK_BACK,
                            or_(RolloutCheck.verdict == "watching", RolloutCheck.id.in_(first)),
                        )
                        .order_by(RolloutCheck.at)
                    )
                ).all()
            )
            rows.sort(key=lambda r: r.id not in first)
            for row in rows:
                change = Change.model_validate(row.change)
                if not _unknown_source(change):
                    continue
                left = deadline - loop.time()
                if left <= 0:
                    break
                async with asyncio.timeout(left):
                    await _delivered(session, api, cluster_id, change, org_id)
                found = change.model_dump(mode="json")
                if found != row.change:
                    row.change = found
                    await session.commit()
    except TimeoutError:
        logger.debug("Rollouts of {}: looking up their commits took too long", cluster_id)
    except Exception as exc:
        logger.warning("Rollout sources of {} failed: {}", cluster_id, type(exc).__name__)


def _status(api: ApiClient, target: Target) -> verify.Rollout | None:
    """The workload's own word on its rollout. None: it is gone."""
    try:
        obj = live.get(api, plan.path_of(target))
    except ApiException as exc:
        if exc.status == 404:
            return None
        raise
    return verify.rollout(target.kind, obj)


def _minutes(span: timedelta) -> str:
    minutes = max(1, round(span.total_seconds() / 60))
    return "1 minute" if minutes == 1 else f"{minutes} minutes"


def decide(
    row: RolloutCheck,
    diagnosis: Diagnosis | None,
    state: verify.Rollout | None,
    blind: bool,
    newer: bool,
    now: datetime,
) -> tuple[str, str] | None:
    """The verdict and its reason, or None to keep watching. ``state`` None: the workload is
    gone. ``blind``: this scan could not read what a verdict needs."""
    age = now - _aware(row.at)
    watched = now - _seen(row)  # never longer than KubeiQ has known about the rollout
    if newer:
        return "inconclusive", "A newer rollout replaced this one before it could be judged"
    if blind:
        if age < GIVE_UP:
            return None
        return "inconclusive", "KubeiQ could not read the cluster well enough to tell"
    if state is None:
        return "inconclusive", "The workload was deleted"
    if diagnosis is not None:
        problem = f"{diagnosis.title.split(': ', 1)[-1]}: {diagnosis.root_cause}"
        if row.failing_before:
            if age < HEALTHY_AFTER:
                return None  # it may still recover
            return "inconclusive", f"It was failing before this rollout and still is. {problem}"
        if age < SETTLE:
            return None
        return "regressed", problem
    if state.never:
        return "inconclusive", state.text
    if state.done and watched >= HEALTHY_AFTER:
        text = f"Every pod runs the new version and nothing failed for {_minutes(watched)}"
        if row.failing_before:
            text = f"It was failing before this rollout and is healthy now. {text}"
        return "healthy", text
    if not state.done and age >= GIVE_UP:
        return "inconclusive", state.text or "The rollout did not finish"
    return None


async def judge(
    session: AsyncSession,
    api: ApiClient,
    report: DiagnosisReport,
    now: datetime,
    org_id: str = DEFAULT_ORG,
) -> list[RolloutCheck]:
    """Decide the open checks of a cluster with what a scan of all of it found. Returns the
    ones this call decided: a check another KubeiQ process decided first is not among them."""
    rows = list(
        (
            await session.scalars(
                select(RolloutCheck)
                .where(
                    RolloutCheck.org_id == org_id,
                    RolloutCheck.cluster_id == report.cluster_id,
                    RolloutCheck.verdict == "watching",
                )
                .order_by(RolloutCheck.at)
            )
        ).all()
    )
    if not rows:
        return []
    blind = any(g.collector in _ESSENTIAL for g in report.gaps)
    failing = {d.workload: d for d in report.diagnoses}
    latest: dict[str, datetime] = {}
    for row in rows:
        latest[row.workload] = max(latest.get(row.workload, _aware(row.at)), _aware(row.at))
    # An automatic fix (ADR 0070) and right-sizing (ADR 0063) check their own rollout, put it back
    # if it went wrong and say so. Until that has ended there is nothing to add; what breaks
    # afterwards is judged.
    fixing = set(
        (
            await session.scalars(
                select(AutofixRun.workload).where(
                    AutofixRun.org_id == org_id,
                    AutofixRun.cluster_id == report.cluster_id,
                    AutofixRun.status.in_(("running", "applied")),
                )
            )
        ).all()
    )
    sizing: set[str] = set()
    if products.is_on("cost"):
        sized = await session.execute(
            select(CostChange.kind, CostChange.namespace, CostChange.name).where(
                CostChange.org_id == org_id,
                CostChange.cluster_id == report.cluster_id,
                CostChange.status.in_(("applying", "applied")),
                # It watches as long as the person chose. Past that, nobody is watching.
                CostChange.watch_until > now - GIVE_UP,
            )
        )
        sizing = {"/".join(found) for found in sized.all()}
    decided: list[RolloutCheck] = []
    for row in rows:
        target = _target(row.workload)
        if target is None:
            continue
        newer = latest[row.workload] > _aware(row.at)
        if not newer and (
            row.workload in sizing or (row.workload in fixing and now - _aware(row.at) < GIVE_UP)
        ):
            continue
        state: verify.Rollout | None = verify.Rollout(done=False)
        unreadable = blind
        if not newer and not blind:
            try:
                state = await asyncio.to_thread(_status, api, target)
            except Exception:
                unreadable = True
        found = decide(row, failing.get(row.workload), state, unreadable, newer, now)
        if found is None:
            continue
        # Only one process moves a check out of "watching", and only that one tells anyone.
        claimed = await session.execute(
            update(RolloutCheck)
            .where(RolloutCheck.id == row.id, RolloutCheck.verdict == "watching")
            .values(verdict=found[0], detail=redact(found[1][:MAX_MASKED])[:1000], decided_at=now)
            .execution_options(synchronize_session=False)
        )
        if int(getattr(claimed, "rowcount", 0) or 0) != 1:
            continue
        await session.refresh(row)
        decided.append(row)
    return decided


def _where(row: RolloutCheck) -> str:
    kind, namespace, name = row.workload.split("/")
    return f"{kind} {name} in {namespace}"


def _summary(row: RolloutCheck, change: Change) -> str:
    """What was rolled out and where it came from, in one line."""
    text = change.title
    source = change.source
    if source and source.commit:
        text += f", synced by {source.tool} from commit {source.commit[:7]}"
        if source.commit_title:
            text += f" ({source.commit_title})"
    elif change.via:
        text += f", with {change.via}"
    return text


def alert_of(row: RolloutCheck, cluster: str) -> Alert | None:
    if row.verdict not in ("regressed", "healthy"):
        return None
    change = Change.model_validate(row.change)
    namespace = row.workload.split("/")[1]
    bad = row.verdict == "regressed"
    query = f"cluster={row.cluster_id}&namespace={namespace}&focus={row.workload}"
    return Alert(
        key=f"rollout:{row.cluster_id}:{row.workload}:{_aware(row.at).isoformat()}",
        rule="rollout.regressed" if bad else "rollout.healthy",
        cluster_id=row.cluster_id,
        cluster=cluster,
        title=f"{'Rollout made it worse' if bad else 'Rollout is healthy'}: {_where(row)}",
        text=f"{_summary(row, change)}\n{row.detail or ''}".strip(),
        link=link(
            f"/doctor?{query}" if bad else f"/manager?cluster={row.cluster_id}&kind=rollouts"
        ),
    )


def comment_text(row: RolloutCheck, cluster: str) -> str:
    words = {"healthy": "Healthy", "regressed": "Regressed", "inconclusive": "Could not tell"}
    change = Change.model_validate(row.change)
    # The host acts on what a comment says (mentions, issue links, bot commands), and the
    # detail repeats a diagnosis, which repeats logs: all of it is made inert and quoted.
    said = [
        f"> {hosted.quoted(_where(row))}, cluster {hosted.code(cluster)}. "
        f"{hosted.quoted(redact(change.title[:MAX_MASKED]))}."
    ]
    if row.detail and row.detail.strip():
        said += [">", f"> {hosted.quoted(redact(row.detail[:MAX_MASKED]), 600)}"]
    return (
        f"**KubeiQ checked the rollout: {words.get(row.verdict, 'Could not tell')}**\n\n"
        + "\n".join(said)
        + "\n\nDecided by KubeiQ's rules from the workload's state after the rollout."
    )


async def _comment(session: AsyncSession, row: RolloutCheck, cluster: str) -> None:
    """One comment on the pull request this rollout came from. Only when the tool's own history
    ties the rollout to the commit, and an admin lets the connection write."""
    source = Change.model_validate(row.change).source
    if not source or not source.exact or not source.pull_number or row.commented:
        return
    repo = repos.parse(source.repo)
    connection = (
        await connections.for_source(
            session,
            row.cluster_id,
            source,
            namespace=row.namespace,
            write=True,
            org_id=row.org_id or DEFAULT_ORG,
        )
        if repo
        else None
    )
    if repo is None or connection is None:
        return
    try:
        client = connections.client(connection)
        await asyncio.to_thread(
            client.comment, repo.path, source.pull_number, comment_text(row, cluster)
        )
    except GitError as exc:
        logger.info("Rollout {}: no comment on the pull request: {}", row.workload, exc)
        return
    row.commented = True
    await audit.record(
        session,
        "KubeiQ",
        COMMENT,
        target=row.workload.replace("/" + row.namespace + "/", "/"),
        cluster_id=row.cluster_id,
        namespace=row.namespace,
        detail=f"Rollout verdict ({row.verdict}) on request {source.pull_number} in "
        f"{repo.host}/{repo.path}",
    )


async def _tell(check_id: str, cluster: str, now: datetime) -> None:
    """The alert and the pull request comment of one decided check, in a session of its own so
    that a failure here costs this check's messages and no other's. Never raises."""
    from kubeiq.db.session import get_sessionmaker

    try:
        async with get_sessionmaker()() as session:
            row = await session.get(RolloutCheck, check_id)
            if row is None:
                return
            try:
                alert = alert_of(row, cluster)
                if alert:
                    await outbox.put(session, alert, now)  # sent now, or when quiet hours end
                    await session.commit()
            except Exception as exc:
                logger.warning("Rollout check {}: alert failed: {}", check_id, type(exc).__name__)
                await session.rollback()
                await session.refresh(row)  # a rollback forgets what was loaded
            await _comment(session, row, cluster)
            await session.commit()
    except Exception as exc:
        logger.warning("Rollout check {}: not told: {}", check_id, type(exc).__name__)


async def after_scan(
    api: ApiClient,
    report: DiagnosisReport,
    cluster: str,
    now: datetime,
    late: timedelta = LATE,
    org_id: str = DEFAULT_ORG,
) -> None:
    """Called by Watch after each scan of a whole cluster. Never raises. ``late``: a rollout
    first seen longer than this after it happened was not watched (two scan intervals)."""
    from kubeiq.db.session import get_sessionmaker

    try:
        async with get_sessionmaker()() as session:
            try:
                await begin(session, report.cluster_id, now, late, org_id)
                await session.commit()
            except IntegrityError:
                await session.rollback()  # another KubeiQ process opened the same checks
            decided = [r.id for r in await judge(session, api, report, now, org_id)]
            await session.commit()
        # Verdicts are saved. The rest talks to Git hosts and channels, within its own limits.
        await fill(api, report.cluster_id, decided, now, org_id)
        for check_id in decided:
            await _tell(check_id, cluster, now)
        async with get_sessionmaker()() as session:
            await session.execute(
                delete(RolloutCheck).where(
                    RolloutCheck.org_id == org_id, RolloutCheck.at < now - KEEP
                )
            )
            await session.commit()
    except Exception as exc:
        logger.warning("Rollout checks of {} failed: {}", report.cluster_id, type(exc).__name__)


async def recent(
    session: AsyncSession,
    cluster_id: str,
    namespace: str | None = None,
    workload: str | None = None,
    limit: int = 100,
    readable: set[str] | None = None,
    org_id: str = DEFAULT_ORG,
) -> list[RolloutCheck]:
    """Newest first. ``readable``: the only namespaces to return (None: all), applied before
    the limit so that rollouts the caller may not see do not use it up."""
    query = select(RolloutCheck).where(
        RolloutCheck.org_id == org_id, RolloutCheck.cluster_id == cluster_id
    )
    if readable is not None:
        query = query.where(RolloutCheck.namespace.in_(sorted(readable)))
    if namespace:
        query = query.where(RolloutCheck.namespace == namespace)
    if workload:
        query = query.where(RolloutCheck.workload == workload)
    rows = await session.scalars(query.order_by(RolloutCheck.at.desc()).limit(limit))
    return list(rows.all())


def kept(rows: list[RolloutCheck], can: Callable[[Permission, str], bool]) -> list[RolloutOut]:
    """The rows a person may read. The reason of a verdict repeats a diagnosis, which quotes logs:
    like the incidents, it is for people who may investigate."""
    return [
        to_out(r) if can("investigate", r.namespace) else to_out(r).model_copy(update=_NO_DETAIL)
        for r in rows
        if can("read", r.namespace)
    ]


_NO_DETAIL = {"detail": None}
