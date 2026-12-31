"""Right-sizing (ADR 0062): the CPU and memory request each container should have, with the
measurements it rests on and the reasons to be careful.

Pure functions. The rules, in order of who wins:

1. A container that was killed for running out of memory, or whose CPU sits at its limit, gets
   more, never less.
2. Memory is never recommended below the highest use that was seen plus a margin.
3. CPU follows the 95th percentile of the hourly peaks of the busiest pod.
4. A small change is no recommendation: nobody should restart pods for 10 millicores.
"""

import math
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Literal

from pydantic import BaseModel

from kubeiq.core.times import UtcDatetime
from kubeiq.products.cost.allocate import GB, Container, Pod, Priced
from kubeiq.products.cost.prices import HOURS_PER_MONTH
from kubeiq.products.cost.usage import ContainerUsage, Series

MEMORY_MARGIN = 0.15  # above the highest use seen
RAISE_AFTER_OOM = 0.25  # above the limit it was killed at
CPU_FLOOR = 0.01  # cores
MEMORY_FLOOR = 32 * 2**20
# A change smaller than both the share and the amount is not worth a restart.
MIN_SHARE = 0.2
MIN_CPU = 0.05
MIN_MEMORY = 64 * 2**20
AT_LIMIT = 0.95  # CPU use this close to the limit is very likely throttled
HIGH_HOURS = 24 * 7 * 0.7  # most of a week measured
MEDIUM_HOURS = 24
APPLICABLE = ("Deployment", "StatefulSet", "DaemonSet")
MIN_APPLY_HOURS = 24  # measured, before KubeiQ changes a workload itself

Confidence = Literal["high", "medium", "low"]
Direction = Literal["lower", "raise", "mixed"]
NoteKind = Literal[
    "oom", "at_limit", "jvm", "python", "autoscaler", "short_history", "first_look", "no_request"
]
_JVM: tuple[str, ...] = ("java", "jdk", "jre", "temurin", "corretto", "tomcat", "spring", "kafka")
_JVM += ("elasticsearch", "cassandra", "jenkins", "keycloak", "zookeeper", "solr", "wildfly")
_PYTHON = ("python", "django", "flask", "gunicorn", "uvicorn", "celery", "airflow", "jupyter")


class Note(BaseModel):
    kind: NoteKind
    text: str


class Amount(BaseModel):
    """One resource of one container. CPU in cores, memory in bytes."""

    request: float | None  # now; None: not set
    limit: float | None
    recommended: float | None  # the request to set; None: leave it
    recommended_limit: float | None = None  # only when the limit has to move with it
    p95: float | None = None
    peak: float | None = None
    mean: float | None = None
    now: float | None = None  # the busiest pod, at this moment


class Recommendation(BaseModel):
    id: str  # namespace/kind/name/container
    namespace: str
    kind: str
    name: str
    container: str
    pods: int
    cpu: Amount
    memory: Amount
    hours: int  # hours that were measured
    samples: int
    since: UtcDatetime | None
    source: str  # where the measurements come from
    confidence: Confidence
    direction: Direction
    monthly: float  # what the workload is charged less a month; negative: more
    notes: list[Note]
    needs_restart: bool  # the app only picks the new memory up when it starts again
    applicable: bool  # KubeiQ can make this change itself
    # Why KubeiQ does not apply it yet, though it could: too little was measured (ADR 0063).
    blocked: str | None = None


class RightSizing(BaseModel):
    cluster_id: str
    currency: str
    source: str
    measured_hours: int  # the longest history behind a recommendation
    metrics: bool  # False: nothing measures this cluster, so there is nothing to recommend
    lower_monthly: float  # what following every "lower" would free
    raise_monthly: float  # what following every "raise" would add
    recommendations: list[Recommendation]
    whole: bool


def summarize(
    cluster_id: str,
    priced: Priced,
    found: list[Recommendation],
    source: str,
    hours: int,
    namespaces: set[str] | None,
) -> RightSizing:
    """What a reader may see: with some namespaces only, the recommendations in them."""
    visible = [r for r in found if namespaces is None or r.namespace in namespaces]
    return RightSizing(
        cluster_id=cluster_id,
        currency=priced.currency,
        source=source,
        measured_hours=hours,
        metrics=bool(priced.metrics),
        lower_monthly=sum(r.monthly for r in visible if r.monthly > 0),
        raise_monthly=-sum(r.monthly for r in visible if r.monthly < 0),
        recommendations=visible,
        whole=namespaces is None,
    )


@dataclass(frozen=True)
class Signals:
    """What else is known about a workload: ``oom`` maps "namespace/kind/name" to when the rules
    last saw it killed for memory; ``scaled`` to the resources its autoscaler scales on."""

    oom: dict[str, datetime]
    scaled: dict[str, set[str]]


def runtime(container: Container) -> Literal["jvm", "python"] | None:
    text = f"{container.image.rsplit('@', 1)[0]} {container.command}".lower()
    if any(word in text for word in _JVM):
        return "jvm"
    if any(word in text for word in _PYTHON):
        return "python"
    return None


def round_cpu(cores: float) -> float:
    """Up to the next 5m below 100m, 10m below a core, 100m above."""
    step = 0.005 if cores < 0.1 else 0.01 if cores < 1 else 0.1
    return round(math.ceil(cores / step - 1e-9) * step, 3)


def round_memory(amount: float) -> float:
    """Up to the next 16Mi below 1Gi, 64Mi above."""
    step = (16 if amount < GB else 64) * 2**20
    return float(math.ceil(amount / step - 1e-9) * step)


def _significant(now: float | None, new: float, least: float) -> bool:
    if now is None:
        return True
    change = abs(new - now) + 1e-9  # 0.25 - 0.2 is a little less than 0.05 in floating point
    return change >= least and change >= MIN_SHARE * now


def autoscaled(priced: Priced) -> dict[str, set[str]]:
    """ "namespace/kind/name" -> the resources a HorizontalPodAutoscaler scales it on."""
    found: dict[str, set[str]] = {}
    for hpa in priced.snapshot.of("horizontalpodautoscalers"):
        spec, meta = hpa.get("spec") or {}, hpa.get("metadata") or {}
        ref = spec.get("scaleTargetRef") or {}
        resources = {
            str((m.get("resource") or m.get("containerResource") or {}).get("name"))
            for m in spec.get("metrics") or []
            if m.get("type") in ("Resource", "ContainerResource")
        }
        key = f"{meta.get('namespace')}/{ref.get('kind')}/{ref.get('name')}"
        found.setdefault(key, set()).update(resources & {"cpu", "memory"})
    return found


def recommend(
    priced: Priced,
    history: dict[Series, ContainerUsage],
    source: str,
    signals: Signals,
    now: datetime | None = None,
) -> list[Recommendation]:
    """One recommendation per container of each workload that should change, largest first."""
    now = now or datetime.now(UTC)
    by_workload: dict[str, list[Pod]] = {}
    for pod in priced.pods:
        if pod.node:  # only what runs is sized
            by_workload.setdefault(pod.workload.key, []).append(pod)
    rates = {n.name: n.rates for n in priced.nodes}
    found = []
    for key, pods in by_workload.items():
        workload = pods[0].workload
        if workload.kind == "Node":  # static pods belong to their node
            continue
        names = {c.name for pod in pods for c in pod.containers}
        for name in sorted(names):
            containers = [(p, c) for p in pods for c in p.containers if c.name == name]
            used = history.get((workload.namespace, workload.kind, workload.name, name))
            made = _one(key, containers, used, source, signals, now)
            if made is None:
                continue
            # What the pods are charged less: each at its own node's rates.
            saving = 0.0
            for pod, c in containers:
                r = rates.get(pod.node or "")
                if r is None:
                    continue
                saving += (
                    _charged(c.cpu_request, made.cpu.recommended, c.cpu_usage) * r.cpu_core_hour
                )
                saving += (
                    _charged(c.memory_request, made.memory.recommended, c.memory_usage)
                    / GB
                    * r.memory_gb_hour
                )
            made.monthly = saving * HOURS_PER_MONTH
            found.append(made)
    found.sort(key=lambda r: (-abs(r.monthly), r.id))
    return found


def _charged(request: float | None, recommended: float | None, usage: float | None) -> float:
    """How much less is charged once the request changes: a pod pays the larger of request and
    use, before and after."""
    if recommended is None:
        return 0.0
    return max(request or 0, usage or 0) - max(recommended, usage or 0)


def _one(
    key: str,
    containers: list[tuple[Pod, Container]],
    used: ContainerUsage | None,
    source: str,
    signals: Signals,
    now: datetime,
) -> Recommendation | None:
    pod, first = containers[0]
    workload = pod.workload
    cpu_now = [c.cpu_usage for _, c in containers if c.cpu_usage is not None]
    memory_now = [c.memory_usage for _, c in containers if c.memory_usage is not None]
    if used is None and not cpu_now:
        return None  # never measured: nothing to say
    notes: list[Note] = []

    def largest(values: list[float | None]) -> float | None:
        present = [v for v in values if v is not None]
        return max(present) if present else None

    cpu = Amount(
        request=largest([c.cpu_request for _, c in containers]),
        limit=largest([c.cpu_limit for _, c in containers]),
        recommended=None,
        now=max(cpu_now, default=None),
    )
    memory = Amount(
        request=largest([c.memory_request for _, c in containers]),
        limit=largest([c.memory_limit for _, c in containers]),
        recommended=None,
        now=max(memory_now, default=None),
    )
    if used is not None:
        cpu.p95, cpu.peak, cpu.mean = used.cpu_p95, used.cpu_peak, used.cpu_mean
        memory.peak, memory.mean = used.memory_peak, used.memory_mean
        hours, samples, since = used.hours, used.samples, used.first
    else:
        hours, samples, since = 0, 1, None
    # With no history the one measurement of now stands in for both, and the page says so.
    cpu_basis = max(cpu.p95 or 0, cpu.now or 0) if used is None else (cpu.p95 or 0)
    memory_peak = max(memory.peak or 0, memory.now or 0)

    if hours >= HIGH_HOURS:
        confidence: Confidence = "high"
    elif hours >= MEDIUM_HOURS:
        confidence = "medium"
    else:
        confidence = "low"
        if used is None:
            notes.append(
                Note(
                    kind="first_look",
                    text="From one measurement taken just now. KubeiQ has no history of this "
                    "workload yet: wait a day before acting on it",
                )
            )
        else:
            notes.append(
                Note(
                    kind="short_history",
                    text=f"Measured for {hours} {'hour' if hours == 1 else 'hours'} only. A daily "
                    "or weekly peak may not be in it yet",
                )
            )

    cpu_target = round_cpu(max(cpu_basis, CPU_FLOOR))
    memory_target = round_memory(max(memory_peak * (1 + MEMORY_MARGIN), MEMORY_FLOOR))

    # Rule 1: what broke gets more.
    killed = [c for _, c in containers if c.oom_killed]
    seen = signals.oom.get(key)
    if killed or seen:
        when = seen
        for c in killed:
            try:
                at = datetime.fromisoformat((c.oom_at or "").replace("Z", "+00:00"))
            except ValueError:
                continue
            when = max(when, at) if when else at
        if when is None or now - when <= timedelta(days=14):
            floor = (memory.limit or memory.request or 0) * (1 + RAISE_AFTER_OOM)
            memory_target = round_memory(max(memory_target, floor))
            ago = _ago(now - when) if when else "recently"
            notes.append(
                Note(
                    kind="oom",
                    text=f"Killed for running out of memory {ago}. The recommendation gives it "
                    "more than the limit it was killed at, never less",
                )
            )
    if cpu.limit and cpu_basis >= AT_LIMIT * cpu.limit:
        cpu_target = round_cpu(max(cpu_target, cpu.limit * (1 + RAISE_AFTER_OOM)))
        cpu.recommended_limit = cpu_target
        notes.append(
            Note(
                kind="at_limit",
                text="Its CPU use reaches its limit, so it is very likely slowed down "
                "(throttled). The recommendation raises the request and the limit",
            )
        )

    if _significant(cpu.request, cpu_target, MIN_CPU):
        cpu.recommended = cpu_target
        if cpu.limit is not None and cpu.limit < cpu_target:
            cpu.recommended_limit = cpu_target
    if _significant(memory.request, memory_target, MIN_MEMORY):
        memory.recommended = memory_target
    # A memory limit below what the container needs kills it, whatever the request says.
    need = round_memory(memory_peak * (1 + MEMORY_MARGIN))
    wanted = max(memory.recommended or 0, need)
    if memory.limit is not None and memory.limit < wanted:
        memory.recommended_limit = round_memory(wanted)
    if cpu.recommended is None and memory.recommended is None and memory.recommended_limit is None:
        return None

    if cpu.request is None or memory.request is None:
        notes.append(
            Note(
                kind="no_request",
                text="It sets no request today, so the scheduler does not know what it needs "
                "and it is the first to be evicted when a node runs short",
            )
        )
    kind = runtime(first)
    memory_changes = memory.recommended is not None or memory.recommended_limit is not None
    if kind == "jvm" and memory_changes:
        notes.append(
            Note(
                kind="jvm",
                text="This looks like a JVM. Its heap is sized when it starts and it keeps the "
                "memory it took, so what it holds is not what it needs. Check -Xmx or "
                "MaxRAMPercentage before lowering memory; the change needs a restart",
            )
        )
    if kind == "python" and memory_changes:
        notes.append(
            Note(
                kind="python",
                text="This looks like Python, which rarely gives memory back once it has used "
                "it. A worker that was restarted recently may still grow; the change needs a "
                "restart",
            )
        )
    scaled = signals.scaled.get(key, set())
    touched = {
        name
        for name, amount in (("cpu", cpu), ("memory", memory))
        if amount.recommended is not None
    }
    if scaled & touched:
        what = " and ".join(sorted(scaled & touched))
        notes.append(
            Note(
                kind="autoscaler",
                text=f"An autoscaler scales this workload on {what} as a share of the request. "
                "A lower request makes it add pods sooner: change the autoscaler's target with it",
            )
        )

    ups = [
        a.recommended > (a.request or 0) for a in (cpu, memory) if a.recommended is not None
    ] or [True]
    direction: Direction = "raise" if all(ups) else "mixed" if any(ups) else "lower"
    return Recommendation(
        id=f"{key}/{first.name}",
        namespace=workload.namespace,
        kind=workload.kind,
        name=workload.name,
        container=first.name,
        pods=len(containers),
        cpu=cpu,
        memory=memory,
        hours=hours,
        samples=samples,
        since=since,
        source=source if used is not None else "metrics-server, now",
        confidence=confidence,
        direction=direction,
        monthly=0.0,
        notes=notes,
        needs_restart=bool(kind) and memory_changes,
        applicable=workload.kind in APPLICABLE,
        blocked=None
        if hours >= MIN_APPLY_HOURS
        else f"KubeiQ has measured this workload for {hours} of the {MIN_APPLY_HOURS} hours it "
        "wants before it changes anything. A day shows the daily peak",
    )


def _ago(delta: timedelta) -> str:
    hours = int(delta.total_seconds() // 3600)
    if hours < 1:
        return "less than an hour ago"
    if hours < 48:
        return f"{hours} {'hour' if hours == 1 else 'hours'} ago"
    return f"{hours // 24} days ago"
