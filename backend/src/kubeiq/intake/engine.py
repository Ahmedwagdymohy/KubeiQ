"""What happens to an alert after it was stored: match it, scan its namespace once however many
alerts are about it, link the diagnosis, and post it if an admin asked for that.

One task per process works through the alerts, and a bounded number of its scans run at a time,
so a flood of alerts waits in line instead of taking the cluster's or the people's turn."""

import asyncio
import re
from collections import defaultdict
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta

from loguru import logger
from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from kubeiq.agent.connection import Task
from kubeiq.agent.diagnosis import Diagnosis, DiagnosisReport
from kubeiq.agent.llm import LLMError
from kubeiq.agent.routing import get_llm
from kubeiq.auth import membership
from kubeiq.auth import repository as auth_repository
from kubeiq.clusters import meta
from kubeiq.clusters.base import ClusterNotFoundError
from kubeiq.clusters.registry import ClusterRegistry
from kubeiq.core import products
from kubeiq.core.config import get_settings
from kubeiq.db.models import (
    DEFAULT_ORG,
    AlertSource,
    AlertState,
    IntakeAlert,
    Investigation,
    InvestigationStatus,
)
from kubeiq.db.session import get_sessionmaker
from kubeiq.intake import service, triage
from kubeiq.intake.match import ClusterNames, NoMatchError, about, find_target
from kubeiq.intake.models import Target
from kubeiq.investigations import repository
from kubeiq.investigations.runner import InvestigationRunner
from kubeiq.notifications import outbox
from kubeiq.notifications import service as notify
from kubeiq.notifications.models import RULES, Alert, Rules, failing_key
from kubeiq.notifications.plain import plain_name
from kubeiq.watch import service as watch

MAX_RUNNING = 2  # of the runner's slots; the others stay free for people
MAX_PER_HOUR = 20  # investigations one source may start
REUSE = timedelta(minutes=10)  # a scan this recent answers for the same namespace
# A storm: for this long, another alert about a workload whose diagnosed alert still fires takes
# that answer. After it, KubeiQ looks again.
SAME_PROBLEM = service.LOOK_AGAIN
JOINED = (
    "The same alert about a workload KubeiQ diagnosed within the last hour, and not more "
    "severe: it shows that diagnosis. No new scan was started"
)
# How bad a sender says it is, across their vocabularies ("P1 - Critical", "sev-2", "crit").
# A word KubeiQ does not know ranks above them all: such an alert is never joined quietly to an
# earlier scan as "the same, and no worse". No word at all ranks lowest, as before.
_RANKS = {
    4: {
        "critical", "crit", "emergency", "emerg", "alert", "fatal", "page", "urgent", "severe",
        "blocker", "disaster", "panic", "p0", "p1", "sev0", "sev1", "s0", "s1",
    },
    3: {"error", "err", "high", "major", "p2", "sev2", "s2"},
    2: {"warning", "warn", "medium", "moderate", "average", "p3", "sev3", "s3"},
    1: {
        "info", "informational", "information", "low", "notice", "minor", "trivial", "debug",
        "none", "ok", "p4", "p5", "sev4", "sev5", "s4", "s5",
    },
}  # fmt: skip
_RANK_OF = {word: rank for rank, words in _RANKS.items() for word in words}
UNKNOWN_RANK = 5
_FILLER = {"severity", "sev", "priority", "level", "prio"}


def severity_rank(severity: str | None) -> int:
    text = (severity or "").strip().lower()
    if not text:
        return 0
    # "sev-2", "SEV 2" and "p_1" are one word; "P1 - Critical" is two, and the worse counts.
    joined = re.sub(r"\b(sev|p|s)[\s_-]+(\d)\b", r"\1\2", text)
    words = [w for w in re.findall(r"[a-z0-9]+", joined) if w not in _FILLER]
    ranks = [_RANK_OF[w] for w in words if w in _RANK_OF]
    return max(ranks) if ranks else UNKNOWN_RANK


OWN_WINDOW = timedelta(days=2)
BATCH = 200
LOOK_BACK = timedelta(hours=1)  # runtime alerts older than this are only shown
ASKED_TOO_LONG = timedelta(minutes=10)
MAX_POSTS = 10  # runtime alerts sent to the channels in an hour
RECORDED = "A security event, not a broken workload, so KubeiQ does not look for a cause. "
SEE_SECURITY = "It is in Cluster Security, under Runtime"
NO_SECURITY = "Cluster Security is not turned on, so it is only listed here"
NO_DOCTOR = "Cluster Doctor is not turned on, so KubeiQ does not look into alerts"
_ESSENTIAL = {"pods", "workloads"}  # without these a scan cannot say that all is well
_OWN_KEY = re.compile(rf"^(?:{'|'.join(re.escape(rule) for rule, _ in RULES)}):")


def _words(text: str) -> str:
    return " ".join(re.findall(r"[a-z0-9]+", text.lower()))


def is_own(alert: IntakeAlert, sent: Sequence[str]) -> bool:
    """Did this alert start as a message KubeiQ sent (by email into PagerDuty, or through a
    webhook)? Looking into it would send another message, and so on."""
    if "[kubeiq]" in alert.title.lower():
        return True
    if any(_OWN_KEY.match(str(v)) for v in (alert.title, *alert.labels.values())):
        return True
    said = _words(f"{alert.title}\n{alert.summary or ''}")
    return any(title in said for title in sent)


class Intake:
    def __init__(self, registry: ClusterRegistry, runner: InvestigationRunner) -> None:
        self.registry = registry
        self.runner = runner
        runner.on_finish = self._ended
        self._worker: asyncio.Task[None] | None = None
        self._again = False
        self._finishing: set[asyncio.Task[None]] = set()
        self._triaging: set[asyncio.Task[None]] = set()

    # --- Life -----------------------------------------------------------------------------

    async def start(self) -> None:
        """After a restart: link the investigations that ended meanwhile, look again at what the
        restart itself cut short, then go on with the alerts that were left."""
        async with get_sessionmaker()() as session:
            rows = await session.execute(
                select(IntakeAlert, Investigation.status)
                .outerjoin(Investigation, Investigation.id == IntakeAlert.investigation_id)
                .where(IntakeAlert.state == "investigating")
            )
            ended: set[str] = set()
            cut = []
            recent = datetime.now(UTC) - repository.RESUME_WITHIN
            for alert, status in rows.all():
                if status in (InvestigationStatus.QUEUED, InvestigationStatus.RUNNING):
                    continue
                if status != InvestigationStatus.COMPLETED and (
                    alert.investigated_at and alert.investigated_at >= recent
                ):
                    cut.append(alert)
                elif alert.investigation_id:
                    ended.add(alert.investigation_id)
            if cut:
                await _set(session, cut, state="received")
        for investigation_id in ended:
            await self.finished(investigation_id)
        self.wake()

    async def shutdown(self) -> None:
        self.runner.on_finish = None
        tasks = [t for t in (self._worker, *self._finishing, *self._triaging) if t and not t.done()]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self._worker = None

    def wake(self) -> None:
        """There may be something to do. Cheap, and safe to call at any time."""
        self._again = True
        if self._worker is None or self._worker.done():
            self._worker = asyncio.create_task(self._work(), name="alert-intake")

    async def _work(self) -> None:
        while self._again:
            self._again = False
            try:
                await self.round()
            except Exception:
                logger.exception("Alert intake failed")

    def _ended(self, investigation_id: str) -> None:
        task = asyncio.create_task(self._finish(investigation_id))
        self._finishing.add(task)
        task.add_done_callback(self._finishing.discard)

    async def _finish(self, investigation_id: str) -> None:
        try:
            await self.finished(investigation_id)
            # Even when it had no alerts left (its source was removed): others wait for its slot.
            self.wake()
        except Exception:
            logger.exception("Could not link investigation {} to its alerts", investigation_id)

    # --- Matching -------------------------------------------------------------------------

    async def round(self) -> None:
        async with get_sessionmaker()() as session:
            more = await self._match(session)
            await self._runtime(session)
            await self._investigate(session)
        if more:
            self._again = True

    async def _match(self, session: AsyncSession) -> bool:
        """Give every new alert its cluster, namespace and workload, or the reason it has none."""
        found = await session.execute(
            select(IntakeAlert, AlertSource)
            .join(AlertSource, AlertSource.id == IntakeAlert.source_id)
            .where(IntakeAlert.state == "received")
            .order_by(IntakeAlert.last_seen)
            .limit(BATCH)
        )
        rows = found.all()
        if not rows:
            return False
        names = await self._cluster_names(session)
        sent = await _sent_titles(session)
        for alert, source in sorted(rows, key=lambda row: row[0].id):  # see service.lock_alerts
            values = _outcome(alert, source, names, sent)
            await session.execute(
                update(IntakeAlert)
                .where(IntakeAlert.id == alert.id, IntakeAlert.state == "received")
                .values(**values)
                .execution_options(synchronize_session=False)
            )
        await session.commit()
        return len(rows) == BATCH

    async def _cluster_names(self, session: AsyncSession) -> dict[str, ClusterNames]:
        """The clusters KubeiQ works with (ADR 0012), by every name people use for them."""
        wanted = await auth_repository.project_clusters(session)
        hidden = await membership.hidden(session)
        settings = await meta.all_rows(session)
        result = {}
        for cluster in self.registry.list_clusters():
            if cluster.id not in wanted or cluster.id in hidden:
                continue
            row = settings.get(cluster.id)
            names = {cluster.id, cluster.id.partition(":")[2], cluster.name}
            if row and row.display_name:
                names.add(row.display_name)
            result[cluster.id] = ClusterNames(cluster.id, frozenset(n.lower() for n in names))
        return result

    # --- Runtime alerts -------------------------------------------------------------------

    async def _runtime(self, session: AsyncSession) -> None:
        """Falco's alerts: post the critical ones if an admin asked for that, and let the model
        say what they mean if the source allows it and Cluster Security is on to show it. No scan:
        a scan of workloads that finds nothing wrong would seem to answer an alert about an
        intruder."""
        now = datetime.now(UTC)
        fresh = (
            IntakeAlert.runtime.is_(True),
            IntakeAlert.state == "recorded",
            IntakeAlert.last_seen >= now - LOOK_BACK,
        )
        loud = await session.scalars(
            select(IntakeAlert)
            .where(*fresh, IntakeAlert.severity.in_(service.LOUD))
            .order_by(IntakeAlert.last_seen.desc())
            .limit(BATCH)
            .execution_options(populate_existing=True)
        )
        await self._post_runtime(session, list(loud.all()), now)

        # Whoever asked is gone: KubeiQ stopped before the model answered.
        lost = (
            IntakeAlert.triage_state == "running",
            IntakeAlert.triaged_at < now - ASKED_TOO_LONG,
        )
        await service.lock_alerts(session, *lost)
        await session.execute(
            update(IntakeAlert)
            .where(*lost)
            .values(triage_state=None)
            .execution_options(synchronize_session=False)
        )
        await session.commit()
        if not products.is_on("security"):
            return  # what the model says is shown there, so nobody would read it
        waiting = await session.scalars(
            select(IntakeAlert)
            .join(AlertSource, AlertSource.id == IntakeAlert.source_id)
            .where(*fresh, IntakeAlert.triage_state.is_(None), AlertSource.use_model.is_(True))
            .order_by(IntakeAlert.first_seen)
            .limit(BATCH)
            .execution_options(populate_existing=True)
        )
        for alert in waiting.all():
            if len(self._triaging) >= MAX_RUNNING:
                break  # their turn comes when one of them ends
            if await self._take_triage(session, alert, now):
                task = asyncio.create_task(self._triage(alert), name=f"triage-{alert.id}")
                self._triaging.add(task)
                task.add_done_callback(self._triaging.discard)

    async def _post_runtime(
        self, session: AsyncSession, alerts: list[IntakeAlert], now: datetime
    ) -> None:
        """One message per alert, again after the cooldown while it goes on. What was run is left
        out: its words are an attacker's, and a channel has other readers than KubeiQ."""
        rules = Rules(**(await notify.load(session))["rules"])
        if "runtime.alert" not in rules.enabled or not alerts:
            return
        from kubeiq.notifications.engine import link  # it reads this package

        where_to = "Cluster Security" if products.is_on("security") else "Falco"
        room = MAX_POSTS - await outbox.recent(session, "runtime.alert", now - timedelta(hours=1))
        for alert in alerts:
            if room <= 0 or not alert.cluster_id:
                return
            cluster = await self._cluster_name(session, alert.cluster_id)
            where = f" in {alert.namespace}" if alert.namespace else ""
            what = plain_name(alert.target or str(alert.labels.get("node") or "") or "a node")
            times = f"{alert.count} times" if alert.count > 1 else "once"
            message = Alert(
                key=f"runtime.alert:{alert.id}",
                rule="runtime.alert",
                cluster_id=alert.cluster_id,
                cluster=cluster,
                title=f"Falco: {plain_name(alert.title)}: {what}{where} on {cluster}",
                text=f"Priority {alert.severity}, seen {times}. Look at it in {where_to}",
                link=link(f"/security?cluster={alert.cluster_id}#runtime"),
            )
            try:
                room -= await outbox.put(
                    session, message, now, timedelta(minutes=rules.cooldown_minutes)
                )
                await session.commit()
            except IntegrityError:  # another process left it at the same moment
                await session.rollback()
                return

    async def _take_triage(self, session: AsyncSession, alert: IntakeAlert, now: datetime) -> bool:
        used = await session.scalar(
            select(func.count())
            .select_from(IntakeAlert)
            .where(
                IntakeAlert.source_id == alert.source_id,
                IntakeAlert.triaged_at >= now - timedelta(hours=1),
            )
        )
        if int(used or 0) >= MAX_PER_HOUR:
            return False
        done = await session.execute(
            update(IntakeAlert)
            .where(IntakeAlert.id == alert.id, IntakeAlert.triage_state.is_(None))
            .values(triage_state="running", triaged_at=now)
            .execution_options(synchronize_session=False)
        )
        await session.commit()
        return bool(getattr(done, "rowcount", 0))

    async def _triage(self, alert: IntakeAlert) -> None:
        """Ask the model once for each alert, not for its repeats."""
        state = "failed"
        try:
            async with get_sessionmaker()() as session:
                llm = await get_llm(session, get_settings(), Task.RUNTIME_ALERT)
            if llm is None:
                result = triage.Triage(error="No AI model is connected")
            else:
                result, state = await triage.assess(llm, alert), "done"
        except (LLMError, ValueError) as exc:
            result = triage.Triage(error=str(exc)[:300])
        except Exception as exc:
            logger.warning("Triage of a runtime alert failed: {}", type(exc).__name__)
            result = triage.Triage(error="The AI model could not be asked")
        async with get_sessionmaker()() as session:
            await _set(session, [alert], triage_state=state, triage=result.model_dump())
        self.wake()

    # --- Investigating --------------------------------------------------------------------

    async def _investigate(self, session: AsyncSession) -> None:
        found = await session.scalars(
            select(IntakeAlert)
            .where(IntakeAlert.state == "waiting")
            .order_by(IntakeAlert.first_seen)
            .limit(BATCH)
            .execution_options(populate_existing=True)
        )
        groups: dict[tuple[str, str], list[IntakeAlert]] = defaultdict(list)
        waiting = found.all()
        if waiting and not products.is_on("doctor"):
            await _set(session, list(waiting), state="skipped", reason=NO_DOCTOR)
            return
        for alert in waiting:
            groups[(alert.cluster_id or "", alert.namespace or "")].append(alert)
        problems: dict[str, str | None] = {}  # cluster -> why it cannot be read, asked once
        for (cluster_id, namespace), alerts in groups.items():
            alerts = await self._same_problem(session, cluster_id, namespace, alerts)
            alerts = await self._reuse(session, cluster_id, namespace, alerts)
            if not alerts:
                continue
            if await _running(session) >= MAX_RUNNING:
                continue  # their turn comes when one of them ends
            source_id = await self._source_with_room(session, alerts)
            if source_id is None:
                reason = (
                    f"This source started {MAX_PER_HOUR} investigations in the last hour, the most "
                    "it may. KubeiQ looks when the alert is sent again"
                )
                await _set(session, alerts, state="skipped", reason=reason)
                continue
            if cluster_id not in problems:
                problems[cluster_id] = await self._problem(cluster_id)
            if problem := problems[cluster_id]:
                await _set(session, alerts, state="failed", reason=problem)
                continue
            investigation = await repository.create(
                session, cluster_id, namespace, origin=f"alert:{source_id}"
            )
            await _set(
                session,
                alerts,
                state="investigating",
                investigation_id=investigation.id,
                investigated_at=datetime.now(UTC),
            )
            self.runner.start(investigation)

    async def _same_problem(
        self, session: AsyncSession, cluster_id: str, namespace: str, alerts: list[IntakeAlert]
    ) -> list[IntakeAlert]:
        """Group a storm: fifty alerts about one broken workload are one investigation, however
        long they keep coming. A new alert that names a workload KubeiQ diagnosed lately, while
        the alert that led there still fires, joins it: same answer, no scan, no second message.
        Returns the alerts that still need a look.

        It joins only when it says nothing new: the same title as an alert already in that
        investigation, and no higher severity than those. A second kind of failure on the
        workload, or the same one getting worse, is looked at.

        Only alerts KubeiQ has not looked at yet: one that went away and came back gets a look of
        its own, because something changed. And only alerts that name a workload: "something in
        this namespace" is not known to be the same problem."""
        fresh = [a for a in alerts if a.investigated_at is None and a.target]
        if not fresh:
            return alerts
        found = await session.scalars(
            select(IntakeAlert)
            .where(
                IntakeAlert.org_id == DEFAULT_ORG,
                IntakeAlert.cluster_id == cluster_id,
                IntakeAlert.namespace == namespace,
                IntakeAlert.state == "diagnosed",
                IntakeAlert.status == "firing",
                IntakeAlert.workload.is_not(None),
                IntakeAlert.investigation_id.is_not(None),
                IntakeAlert.investigated_at >= datetime.now(UTC) - SAME_PROBLEM,
            )
            .order_by(IntakeAlert.investigated_at.desc())
            .limit(50)
            .execution_options(populate_existing=True)
        )
        # Plain values: the rows are not to be read again after a commit.
        rows = found.all()
        known: list[tuple[str, dict[str, object]]] = [
            (
                k.workload or "",
                {
                    "workload": k.workload,
                    "root_cause": k.root_cause,
                    "investigation_id": k.investigation_id,
                    "incident_id": k.incident_id,
                    # The first one's, so the hour does not start again with every alert.
                    "investigated_at": k.investigated_at,
                },
            )
            for k in rows
        ]
        # What each workload of each investigation has been told so far: which alerts, and how
        # bad at most. Per workload: an alert another workload of the same scan got says nothing
        # about this one.
        heard: dict[tuple[str, str], tuple[set[str], int]] = {}
        for k in rows:
            key = (k.investigation_id or "", k.workload or "")
            titles, worst = heard.setdefault(key, (set(), 0))
            titles.add(k.title)
            heard[key] = (titles, max(worst, severity_rank(k.severity)))
        targets = [(a, service.target_of(a), a.title, severity_rank(a.severity)) for a in fresh]
        left = [a for a in alerts if a not in fresh]
        for alert, target, title, rank in targets:
            first = next((v for w, v in known if target and about(target, w)), None)
            titles, worst = (
                heard.get((str(first["investigation_id"]), str(first["workload"])), (set(), 0))
                if first
                else (set(), 0)
            )
            if first is None or title not in titles or rank > worst:
                left.append(alert)
            else:
                await _set(session, [alert], state="diagnosed", reason=JOINED, **first)
        return left

    async def _reuse(
        self, session: AsyncSession, cluster_id: str, namespace: str, alerts: list[IntakeAlert]
    ) -> list[IntakeAlert]:
        """Join a scan of the same namespace that is under way, or take the answer of one that
        just ended. Returns the alerts that still need their own."""
        recent = await session.scalar(
            select(Investigation)
            .where(
                Investigation.org_id == DEFAULT_ORG,
                Investigation.cluster_id == cluster_id,
                Investigation.namespace == namespace,
                Investigation.origin.is_not(None),
                Investigation.status != InvestigationStatus.FAILED,
                Investigation.created_at >= datetime.now(UTC) - REUSE,
            )
            .order_by(Investigation.created_at.desc())
            .limit(1)
        )
        if recent is None:
            return alerts
        if not InvestigationStatus(recent.status).finished:
            await _set(
                session,
                alerts,
                state="investigating",
                investigation_id=recent.id,
                investigated_at=datetime.now(UTC),
            )
            # It may have ended in between, before these were linked.
            self._ended(recent.id)
            return []
        report = DiagnosisReport.model_validate(recent.report) if recent.report else None
        answered = [a for a in alerts if report and _diagnosis(report, a)]
        if answered:
            await _set(
                session,
                answered,
                state="investigating",
                investigation_id=recent.id,
                investigated_at=datetime.now(UTC),
            )
            self._ended(recent.id)
        return [a for a in alerts if a not in answered]

    async def _source_with_room(
        self, session: AsyncSession, alerts: list[IntakeAlert]
    ) -> str | None:
        for source_id in dict.fromkeys(a.source_id for a in alerts):
            started = await session.scalar(
                select(func.count())
                .select_from(Investigation)
                .where(
                    Investigation.origin == f"alert:{source_id}",
                    Investigation.created_at >= datetime.now(UTC) - timedelta(hours=1),
                )
            )
            if int(started or 0) < MAX_PER_HOUR:
                return source_id
        return None

    async def _problem(self, cluster_id: str) -> str | None:
        try:
            status = await self.registry.check(cluster_id)
        except ClusterNotFoundError:
            return "The cluster is no longer connected"
        if not status.reachable:
            return status.error or "The cluster is unreachable"
        if status.can_read is False:
            return status.error or "KubeiQ may not read this cluster"
        return None

    # --- The answer -----------------------------------------------------------------------

    async def finished(self, investigation_id: str) -> bool:
        """Give the alerts of an investigation its result. False when it has none."""
        async with get_sessionmaker()() as session:
            rows = await session.scalars(
                select(IntakeAlert)
                .where(
                    IntakeAlert.investigation_id == investigation_id,
                    IntakeAlert.state == "investigating",
                )
                .order_by(IntakeAlert.first_seen)
            )
            alerts = list(rows.all())
            if not alerts:
                return False
            investigation = await repository.get(session, investigation_id)
            if investigation and not InvestigationStatus(investigation.status).finished:
                return False
            if investigation is None or not investigation.report:
                reason = investigation.error if investigation else None
                await _set(
                    session, alerts, state="failed", reason=reason or "The investigation failed"
                )
                return True
            report = DiagnosisReport.model_validate(investigation.report)
            await self._answer(session, investigation, report, alerts)
        return True

    async def _answer(
        self,
        session: AsyncSession,
        investigation: Investigation,
        report: DiagnosisReport,
        alerts: list[IntakeAlert],
    ) -> None:
        incidents = {
            i.workload: i.id for i in await watch.open_incidents(session, investigation.cluster_id)
        }
        found: list[tuple[IntakeAlert, Diagnosis]] = []
        for alert in alerts:
            diagnosis = _diagnosis(report, alert)
            if diagnosis is not None:
                await _set(
                    session,
                    [alert],
                    state="diagnosed",
                    reason=None,
                    workload=diagnosis.workload,
                    root_cause=diagnosis.root_cause,
                    incident_id=incidents.get(diagnosis.workload),
                )
                found.append((alert, diagnosis))
            elif alert.first_seen > investigation.created_at:
                # It joined a scan that was already looking: give it one of its own.
                await _set(session, [alert], state="waiting")
            else:
                state, reason = _nothing(report, alert)
                await _set(
                    session, [alert], state=state, reason=reason, workload=None, root_cause=None
                )
        await self._post(session, investigation, found)

    async def _post(
        self,
        session: AsyncSession,
        investigation: Investigation,
        found: list[tuple[IntakeAlert, Diagnosis]],
    ) -> None:
        """One message per workload, unless Watch or another alert already said it."""
        rules = Rules(**(await notify.load(session))["rules"])
        if "alert.diagnosed" not in rules.enabled or not found:
            return
        now = datetime.now(UTC)
        said = set(
            await service.posted_since(session, now - timedelta(minutes=rules.cooldown_minutes))
        )
        watched = await session.scalars(
            select(AlertState.key).where(
                AlertState.org_id == DEFAULT_ORG,
                AlertState.kind == "firing",
                AlertState.last_sent.is_not(None),
            )
        )
        said |= set(watched.all())
        cluster = await self._cluster_name(session, investigation.cluster_id)
        from kubeiq.notifications.engine import link  # it reads this package

        for alert, diagnosis in found:
            key = failing_key(investigation.cluster_id, diagnosis.workload)
            fresh = await session.get(IntakeAlert, alert.id, populate_existing=True)
            if key in said or fresh is None or fresh.status == "resolved":
                continue
            said.add(key)
            source = await session.get(AlertSource, alert.source_id)
            kind, *_, name = diagnosis.workload.split("/")
            message = Alert(
                key=key,
                rule="alert.diagnosed",
                cluster_id=investigation.cluster_id,
                cluster=cluster,
                title=f"{plain_name(alert.title)}: {kind} {name} in {alert.namespace} on {cluster}",
                text=diagnosis.root_cause
                + (f"\nFix: {diagnosis.short_fix}" if diagnosis.short_fix else "")
                + (f"\nAlert from {source.name}" if source else ""),
                link=link(f"/doctor?id={investigation.id}&focus={diagnosis.workload}"),
            )
            if await notify.dispatch(session, message, now):
                await _set(
                    session, [alert], posted_at=now, posted_key=key, posted_title=message.title
                )

    async def _cluster_name(self, session: AsyncSession, cluster_id: str) -> str:
        try:
            name = self.registry.get_cluster(cluster_id).name
        except ClusterNotFoundError:
            name = cluster_id.partition(":")[2]
        return (await meta.get(session, cluster_id)).display_name or name


async def _set(session: AsyncSession, alerts: list[IntakeAlert], **values: object) -> None:
    """Straight to the database: a delivery may change or drop these rows meanwhile."""
    these = IntakeAlert.id.in_([a.id for a in alerts])
    await service.lock_alerts(session, these)
    await session.execute(
        update(IntakeAlert)
        .where(these)
        .values(**values)
        .execution_options(synchronize_session=False)
    )
    await session.commit()


async def _running(session: AsyncSession) -> int:
    count = await session.scalar(
        select(func.count())
        .select_from(Investigation)
        .where(
            Investigation.origin.is_not(None),
            Investigation.status.in_([InvestigationStatus.QUEUED, InvestigationStatus.RUNNING]),
        )
    )
    return int(count or 0)


async def _sent_titles(session: AsyncSession) -> list[str]:
    """The titles of what KubeiQ sent lately, as plain words. Short ones could be anyone's."""
    rows = await session.scalars(
        select(AlertState.alert).where(
            AlertState.org_id == DEFAULT_ORG, AlertState.kind == "firing"
        )
    )
    titles = [str(alert.get("title") or "") for alert in rows.all() if alert]
    titles += await service.posted_titles(session, datetime.now(UTC) - OWN_WINDOW)
    titles += await outbox.titles(session, datetime.now(UTC) - OWN_WINDOW)
    return [words for title in titles if len(words := _words(title)) >= 16]


def _outcome(
    alert: IntakeAlert, source: AlertSource, names: dict[str, ClusterNames], sent: list[str]
) -> dict[str, object]:
    """The columns one alert gets from matching."""
    nothing: dict[str, object] = {
        "cluster_id": None,
        "namespace": None,
        "target": None,
        "target_kind": None,
        "workload": None,
        "root_cause": None,
    }
    # The words in a runtime alert are an attacker's: they must not make KubeiQ take it for its own.
    if not alert.runtime and is_own(alert, sent):
        return nothing | {"state": "ignored", "reason": "KubeiQ sent this message itself"}
    scopes = service.scopes_of(source)
    clusters = [names[s.cluster_id] for s in scopes if s.cluster_id in names]
    labels = {str(k): str(v) for k, v in alert.labels.items()}
    try:
        mapping = service.mapping_of(source)
        target = find_target(labels, mapping, scopes, clusters, nodes=alert.runtime)
    except NoMatchError as exc:
        return nothing | {"state": "unmatched", "reason": str(exc)}
    return {
        "state": "recorded" if alert.runtime else "waiting",
        "reason": _recorded() if alert.runtime else None,
        "cluster_id": target.cluster_id,
        "namespace": target.namespace,
        "target": target.name,
        "target_kind": target.kind,
    }


def _recorded() -> str:
    return RECORDED + (SEE_SECURITY if products.is_on("security") else NO_SECURITY)


def _diagnosis(report: DiagnosisReport, alert: IntakeAlert) -> Diagnosis | None:
    """What the scan found about the alert's workload. An alert about a namespace gets the most
    severe problem in it (reports list those first)."""
    target: Target | None = service.target_of(alert)
    if target is None:
        return None
    return next((d for d in report.diagnoses if about(target, d.workload, d.affected)), None)


def _nothing(report: DiagnosisReport, alert: IntakeAlert) -> tuple[str, str]:
    """(state, reason) when the scan found nothing about the alert, said without guessing."""
    if gap := next((g for g in report.gaps if g.collector in _ESSENTIAL), None):
        return "failed", f"KubeiQ could not read the {gap.collector}. {gap.error}"
    checked = report.checked
    if not checked.get("pods") and not checked.get("workloads"):
        return "clear", f"There are no pods or workloads in namespace {alert.namespace}"
    what = alert.target or f"namespace {alert.namespace}"
    others = len(report.diagnoses)
    if others:
        more = "1 other problem" if others == 1 else f"{others} other problems"
        return "clear", f"No problem found on {what}. The scan found {more} in {alert.namespace}"
    return "clear", f"No problem found on {what}"
