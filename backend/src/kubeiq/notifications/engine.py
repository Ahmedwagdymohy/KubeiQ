"""The alert engine: once a minute, one look per cluster (status, nodes, warning events) plus
the incidents Watch has open feed every rule. An alert is sent when it starts, again after
the cooldown if it is still on, and once more when it is resolved."""

import asyncio
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from kubernetes.client import ApiClient, CoreV1Api
from loguru import logger
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from kubeiq.auth import membership, plan
from kubeiq.auth import repository as auth_repository
from kubeiq.clusters.registry import ClusterRegistry
from kubeiq.core import products
from kubeiq.core.config import get_settings
from kubeiq.core.k8s import REQUEST_TIMEOUT
from kubeiq.db.models import DEFAULT_ORG, AlertState
from kubeiq.db.session import get_sessionmaker
from kubeiq.intake import service as intake
from kubeiq.memory import service as memory
from kubeiq.notifications import outbox, sentence, service
from kubeiq.notifications.models import Alert, Rules, failing_key
from kubeiq.security.redaction import redact
from kubeiq.watch import service as watch

NO_RESOLVE = {"event.reason", "investigation.critical", "plan.limit"}
ONCE = {"plan.limit"}  # said once when it starts; no reminders (a free install sits at 1 project)


@dataclass
class State:
    """In memory between rounds, saved after each one (``alert_states``) and loaded again
    after a restart, so alerts are neither sent twice nor left unresolved."""

    first_seen: dict[str, datetime] = field(default_factory=dict)  # failing since (debounce)
    firing: dict[str, tuple[Alert, datetime | None]] = field(default_factory=dict)  # last sent
    events_seen: set[str] = field(default_factory=set)
    loaded: bool = False

    async def load(self, session: AsyncSession) -> None:
        rows = (
            await session.scalars(select(AlertState).where(AlertState.org_id == DEFAULT_ORG))
        ).all()
        for row in rows:
            if row.kind == "pending":
                self.first_seen.setdefault(row.key, _aware(row.since))
            elif row.kind == "event":
                self.events_seen.add(row.key)
            elif row.kind == "firing" and row.alert and row.key not in self.firing:
                last = _aware(row.last_sent) if row.last_sent else None
                self.firing[row.key] = (Alert(**row.alert), last)
        self.loaded = True

    async def save(self, session: AsyncSession, now: datetime) -> None:
        await session.execute(delete(AlertState).where(AlertState.org_id == DEFAULT_ORG))
        session.add_all(
            [AlertState(kind="pending", key=k, since=since) for k, since in self.first_seen.items()]
            + [AlertState(kind="event", key=k, since=now) for k in self.events_seen]
            + [
                AlertState(
                    kind="firing", key=k, alert=alert.model_dump(), since=now, last_sent=last
                )
                for k, (alert, last) in self.firing.items()
            ]
        )
        await session.commit()


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=UTC)  # SQLite drops the zone


STATE = State()


def link(path: str) -> str | None:
    """Overview instead, when the page belongs to a product that is off."""
    base = get_settings().app_url
    return f"{base.rstrip('/')}{products.page(path)}" if base else None


async def _seen_before(session: AsyncSession, incident: Any, now: datetime) -> str | None:
    """Team Memory in one sentence. A channel is read by people KubeiQ does not know, so only
    what comes from the namespace the alert is about, and never the text of a note."""
    readers = memory.within(incident.cluster_id, incident.namespace)
    ask = memory.Ask(
        incident.id, incident.cluster_id, watch.signature_of(incident), watch.began(incident)
    )
    recalled = (await memory.recall(session, readers, [ask], now)).get(incident.id)
    return recalled.text if recalled else None


async def incident_alerts(
    session: AsyncSession, clusters: dict[str, str], rules: Rules, now: datetime
) -> list[Alert]:
    """What Watch has open: each failing workload with its root cause and the fix. An incident
    waits ``failing_minutes`` before it alerts, so a rollout that settles says nothing."""
    alerts: list[Alert] = []
    ready = []
    for incident in await watch.open_incidents(session):
        name = clusters.get(incident.cluster_id)
        if name is None or incident.severity != "critical":
            continue
        if now - _aware(incident.first_seen) < timedelta(minutes=rules.failing_minutes):
            continue
        ready.append((name, incident))
    for name, incident in ready:
        parts = incident.workload.split("/")
        kind, what = parts[0], parts[-1]
        namespace = incident.namespace or ""
        where = f" in {namespace}" if namespace else ""
        lines = [incident.root_cause]
        if incident.command:
            lines.append(f"Fix: {incident.command}")
        times = watch.times_text(incident.recurrence)
        if before := await _seen_before(session, incident, now):
            lines.append(before)
        lines.append(f"Failing {watch.since_text(incident, now)}" + (f". {times}" if times else ""))
        alerts.append(
            Alert(
                key=failing_key(incident.cluster_id, incident.workload),
                rule="workload.failing",
                cluster_id=incident.cluster_id,
                cluster=name,
                title=f"{kind} {what}{where} is failing on {name}: {incident.type}",
                text="\n".join(lines),
                link=link(
                    f"/doctor?cluster={incident.cluster_id}&namespace={namespace}"
                    f"&focus={incident.workload}"
                ),
            )
        )
    return alerts


def observe(
    api: ApiClient, cluster_id: str, cluster: str, rules: Rules, now: datetime
) -> list[Alert]:
    """Everything wrong in one cluster right now (runs in a thread)."""
    core = CoreV1Api(api)
    alerts: list[Alert] = []
    nodes: list[Any] = core.list_node(_request_timeout=REQUEST_TIMEOUT).items
    for node in nodes:
        ready = any(c.type == "Ready" and c.status == "True" for c in node.status.conditions or [])
        if not ready:
            alerts.append(
                Alert(
                    key=f"node.not_ready:{cluster_id}:{node.metadata.name}",
                    rule="node.not_ready",
                    cluster_id=cluster_id,
                    cluster=cluster,
                    title=f"Node {node.metadata.name} is NotReady in {cluster}",
                    text="Its pods may be evicted and new pods will not be scheduled there.",
                    link=link(
                        f"/manager?cluster={cluster_id}&kind=core/v1/nodes&name={node.metadata.name}"
                    ),
                )
            )
    if "event.reason" in rules.enabled and rules.event_reasons:
        wanted = set(rules.event_reasons)
        events: list[Any] = core.list_event_for_all_namespaces(
            field_selector="type=Warning", limit=500, _request_timeout=REQUEST_TIMEOUT
        ).items
        for e in events:
            when = e.last_timestamp or e.event_time or e.metadata.creation_timestamp
            if e.reason not in wanted or not when or now - when > timedelta(minutes=10):
                continue
            uid = f"{e.metadata.uid}:{e.count}"
            if uid in STATE.events_seen:
                continue
            STATE.events_seen.add(uid)
            obj = e.involved_object
            alerts.append(
                Alert(
                    key=f"event.reason:{uid}",
                    rule="event.reason",
                    cluster_id=cluster_id,
                    cluster=cluster,
                    title=f"{e.reason} on {obj.kind} {obj.namespace or ''}/{obj.name} in {cluster}",
                    text=redact((e.message or "").strip())[:500],
                    link=link("/timeline"),
                )
            )
        if len(STATE.events_seen) > 5000:
            STATE.events_seen.clear()
    return alerts


async def evaluate(registry: ClusterRegistry, now: datetime | None = None) -> list[Alert]:
    """One round: what is wrong now, compared with what was; send starts, repeats, resolutions."""
    now = now or datetime.now(UTC)
    async with get_sessionmaker()() as session:
        doc = await service.load(session)
        if not any(c.get("enabled", True) for c in doc["channels"]):
            return []
        rules = Rules(**doc["rules"])
        wanted = await auth_repository.project_clusters(session)
        hidden = await membership.hidden(session)
        projects = await auth_repository.list_projects(session)
        users = await auth_repository.count_users(session)
        if not STATE.loaded:
            await STATE.load(session)
    current: list[Alert] = []
    unknown: set[str] = set()  # clusters KubeiQ could not look at this round
    watched: dict[str, str] = {}
    for cluster in registry.list_clusters():
        if cluster.id not in wanted or cluster.id in hidden:
            continue
        watched[cluster.id] = cluster.name
        status = await registry.check(cluster.id)
        if not status.reachable and status.can_read is not False:
            unknown.add(cluster.id)
            current.append(
                Alert(
                    key=f"cluster.unreachable:{cluster.id}",
                    rule="cluster.unreachable",
                    cluster_id=cluster.id,
                    cluster=cluster.name,
                    title=f"{cluster.name} is unreachable",
                    text=status.error or "KubeiQ cannot reach its API server.",
                    link=link("/settings#clusters"),
                )
            )
            continue
        if status.can_read is False:
            unknown.add(cluster.id)
            current.append(
                Alert(
                    key=f"cluster.no_access:{cluster.id}",
                    rule="cluster.no_access",
                    cluster_id=cluster.id,
                    cluster=cluster.name,
                    title=f"KubeiQ lost read access to {cluster.name}",
                    text=status.error or "Investigations and views fail until access is fixed.",
                    link=link("/settings#clusters"),
                )
            )
            continue
        try:
            api = registry.api_client(cluster.id)
            current += await asyncio.wait_for(
                asyncio.to_thread(observe, api, cluster.id, cluster.name, rules, now), 30
            )
        except Exception as exc:
            unknown.add(cluster.id)
            logger.debug("Alert check failed for {}: {}", cluster.id, exc)
    async with get_sessionmaker()() as session:
        current += await incident_alerts(session, watched, rules, now)
        # A diagnosis Alert Intake posted counts as the first message about that workload.
        cooldown = timedelta(minutes=rules.cooldown_minutes)
        said = await intake.posted_since(session, now - cooldown)
    limits = [
        ("users", users, plan.max_users()),
        ("projects", len(projects), plan.max_projects()),
        ("clusters", len(auth_repository.clusters_of(projects)), plan.max_clusters()),
    ]
    for what, used, most in limits:
        if plan.reached(used, most):
            current.append(
                Alert(
                    key=f"plan.limit:{what}",
                    rule="plan.limit",
                    cluster_id=None,
                    cluster=None,
                    title=f"The {plan.plan_name()} plan's {what} limit is reached",
                    text=f"{used} of {most} {what}. {plan.upgrade_hint()}",
                    link=link("/settings#license"),
                )
            )

    def last_sent(alert: Alert) -> datetime | None:
        before = STATE.firing[alert.key][1] if alert.key in STATE.firing else None
        return before or said.get(alert.key)

    def due(alert: Alert) -> bool:
        last = last_sent(alert)
        return last is None or (now - last >= cooldown and alert.rule not in ONCE)

    if rules.ai_summary:
        for alert in current:
            _keep_sentence(alert, STATE.firing.get(alert.key))
        await _explain([a for a in current if due(a)], now)
    sent: list[Alert] = []
    async with get_sessionmaker()() as session:
        live = {a.key for a in current}
        said |= await intake.posted_since(session, now - cooldown)  # posted during the wait
        for alert in current:
            last = last_sent(alert)
            if due(alert):
                count = await service.dispatch(session, alert, now)
                STATE.firing[alert.key] = (alert, now if count else last)
                if count:
                    sent.append(alert)
            else:
                STATE.firing[alert.key] = (alert, last)
        for key, (alert, last) in list(STATE.firing.items()):
            if key in live:
                continue
            # A workload on a cluster KubeiQ cannot see is unknown, not fixed: keep the alert
            # until the cluster answers again.
            if alert.cluster_id in unknown and not alert.rule.startswith("cluster."):
                continue
            del STATE.firing[key]
            if alert.rule in NO_RESOLVE or last is None:
                continue
            resolved = alert.model_copy(
                update={
                    "resolved": True,
                    "title": f"Resolved: {alert.title}",
                    "text": "It is back to normal.",
                    "ai_summary": None,
                    "ai_model": None,
                    "ai_fell_back": False,
                }
            )
            if await service.dispatch(session, resolved, now):
                sent.append(resolved)
        await STATE.save(session, now)
    return sent


def _keep_sentence(alert: Alert, previous: tuple[Alert, datetime | None] | None) -> None:
    """A reminder of the same problem says the same thing: no second model call."""
    if previous and previous[0].title == alert.title:
        # The first line is the cause; the others change by themselves ("Failing since ...").
        if previous[0].text.split("\n")[0] == alert.text.split("\n")[0]:
            alert.ai_summary = previous[0].ai_summary
            alert.ai_model, alert.ai_fell_back = previous[0].ai_model, previous[0].ai_fell_back


async def _explain(alerts: list[Alert], now: datetime) -> None:
    """Add AI sentences to the alerts that go somewhere now."""
    async with get_sessionmaker()() as session:
        going = [a for a in alerts if await service.receivers(session, a, now)]
    await sentence.add_sentences(going)


async def investigation_finished(cluster_id: str, investigation_id: str, report: Any) -> None:
    """Called when Cluster Doctor finishes: a critical diagnosis is worth an alert."""
    critical = [d for d in report.diagnoses if d.severity == "critical"]
    if not critical:
        return
    first = critical[0]
    alert = Alert(
        key=f"investigation.critical:{investigation_id}",
        rule="investigation.critical",
        cluster_id=cluster_id,
        cluster=cluster_id.split(":", 1)[-1],
        title=f"Cluster Doctor: {first.title}",
        text=f"{first.root_cause}"
        + (f"\nFix: {first.short_fix}" if first.short_fix else "")
        + (f"\n{len(critical) - 1} more critical issues" if len(critical) > 1 else ""),
        link=link(f"/doctor?id={investigation_id}"),
    )
    try:
        async with get_sessionmaker()() as session:
            rules = Rules(**(await service.load(session))["rules"])
        if rules.ai_summary:
            await _explain([alert], datetime.now(UTC))
        async with get_sessionmaker()() as session:
            await service.dispatch(session, alert)
    except Exception:
        logger.exception("Could not send the investigation alert")


async def run_forever(registry: ClusterRegistry, interval: float) -> None:
    while True:
        try:
            # First: it needs no cluster, and looking at one that is down takes a while.
            async with get_sessionmaker()() as session:
                await outbox.deliver(session)
        except Exception:
            logger.exception("Could not send waiting messages")
        try:
            await evaluate(registry)
        except Exception:
            logger.exception("Alert check failed")
        await asyncio.sleep(interval)
