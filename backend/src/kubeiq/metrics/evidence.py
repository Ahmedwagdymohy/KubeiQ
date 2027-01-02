"""What the metrics say about the workloads of one scan: a few fixed queries, never a dump.

The rules in ``detectors/metrics.py`` read these facts like any other evidence. Each fact keeps
the query it came from, so a diagnosis can show it and a person can run it again.
"""

import asyncio
import re
from datetime import datetime, timedelta

from loguru import logger

from kubeiq.collectors.models import (
    EvidenceBundle,
    MetricFact,
    PodSnapshot,
    WorkloadSnapshot,
)
from kubeiq.metrics.client import MetricsSource
from kubeiq.metrics.models import MetricsError, Series

THROTTLE_WINDOW = "10m"
THROTTLE_FLOOR = 0.25  # a quarter of the CPU periods throttled, before it is worth a line
TREND_MINUTES = 60
ROLLOUT_MINUTES = 60  # how far back a rollout counts as "just before"
MAX_TREND_QUERIES = 4
MAX_ROLLOUT_QUERIES = 4
EVIDENCE_TIMEOUT = 25.0  # for all of it: metrics are extra, a scan never waits long for them
_NAME = re.compile(r"^[a-z0-9]([-a-z0-9.]*[a-z0-9])?$")


def _safe(*names: str) -> bool:
    """Names go into queries as label values. Kubernetes names cannot hold a quote, and this
    makes sure of it for whatever else ends up here."""
    return all(_NAME.fullmatch(name) for name in names)


def throttling_query(namespace: str | None) -> str:
    match = f'namespace="{namespace}",' if namespace else ""
    labels = f'{{{match}container!="",container!="POD"}}'
    return (
        "topk(20, sum by (namespace, pod, container) "
        f"(rate(container_cpu_cfs_throttled_periods_total{labels}[{THROTTLE_WINDOW}])) "
        "/ sum by (namespace, pod, container) "
        f"(rate(container_cpu_cfs_periods_total{labels}[{THROTTLE_WINDOW}])) "
        f"> {THROTTLE_FLOOR})"
    )


def memory_query(namespace: str, pod: str, container: str) -> str:
    return (
        "max by (pod, container) (container_memory_working_set_bytes"
        f'{{namespace="{namespace}",pod="{pod}",container="{container}"}})'
    )


def error_rate_queries(namespace: str, workload: str, services: list[str]) -> list[str]:
    """The share of 5xx answers, from the two places that count requests without the app's help:
    a service mesh (Istio) and the ingress controller (ingress-nginx)."""
    queries = [
        "sum(rate(istio_requests_total{"
        f'destination_workload="{workload}",destination_workload_namespace="{namespace}",'
        'response_code=~"5.."}[5m])) / sum(rate(istio_requests_total{'
        f'destination_workload="{workload}",destination_workload_namespace="{namespace}"'
        "}[5m]))"
    ]
    for service in services[:2]:
        for prefix in ("exported_", ""):
            where = f'{prefix}namespace="{namespace}",{prefix}service="{service}"'
            queries.append(
                f'sum(rate(nginx_ingress_controller_requests{{{where},status=~"5.."}}[5m]))'
                f" / sum(rate(nginx_ingress_controller_requests{{{where}}}[5m]))"
            )
    return queries


async def _throttling(source: MetricsSource, bundle: EvidenceBundle) -> list[MetricFact]:
    namespace = bundle.scope.namespace
    if namespace and not _safe(namespace):
        return []
    query = throttling_query(namespace)
    result = await source.instant(query)
    known = {(p.namespace, p.name): p for p in bundle.pods}
    facts = []
    for series in result.series:
        labels = series.labels
        pod = known.get((labels.get("namespace", ""), labels.get("pod", "")))
        if pod is None or series.last is None:
            continue  # a pod that is gone, or one the scan may not see
        facts.append(
            MetricFact(
                kind="cpu_throttling",
                ref=pod.ref,
                container=labels.get("container"),
                value=round(min(series.last, 1.0), 3),
                query=query,
            )
        )
    return facts


def trend(series: Series) -> tuple[float, float, float] | None:
    """(minutes of growth, bytes at its start, bytes at its end) of the climb that ends at the
    highest point. A restart shows as a drop, so the climb is followed back only until memory
    was lower than a point after it by more than a tenth of the peak."""
    points = series.points
    if len(points) < 4:
        return None
    top = max(range(len(points)), key=lambda i: points[i][1])
    peak = points[top][1]
    if peak <= 0:
        return None
    start = top
    while start > 0 and points[start - 1][1] <= points[start][1] + 0.1 * peak:
        start -= 1
    minutes = (points[top][0] - points[start][0]) / 60
    return round(minutes, 1), points[start][1], peak


async def _memory(source: MetricsSource, bundle: EvidenceBundle) -> list[MetricFact]:
    killed: list[tuple[PodSnapshot, str]] = [
        (pod, c.name)
        for pod in bundle.unhealthy_pods
        for c in pod.containers
        if "OOMKilled" in (c.reason, c.last_reason)
    ]
    end = bundle.collected_at
    start = end - timedelta(minutes=TREND_MINUTES)
    facts = []
    for pod, container in killed[:MAX_TREND_QUERIES]:
        if not _safe(pod.namespace, pod.name, container):
            continue
        query = memory_query(pod.namespace, pod.name, container)
        result = await source.range(query, start, end, 30)
        found = trend(result.series[0]) if result.series else None
        if found is None:
            continue
        minutes, low, high = found
        facts.append(
            MetricFact(
                kind="memory_trend",
                ref=pod.ref,
                container=container,
                value=minutes,
                query=query,
                details={"from_bytes": low, "to_bytes": high, "window_minutes": TREND_MINUTES},
            )
        )
    return facts


def rolled_out(workload: WorkloadSnapshot, now: datetime) -> datetime | None:
    """When the workload's newest ReplicaSet became available, if that was just now."""
    for condition in workload.conditions:
        if (
            condition.type == "Progressing"
            and condition.reason == "NewReplicaSetAvailable"
            and condition.since is not None
            and timedelta(minutes=3) <= now - condition.since <= timedelta(minutes=ROLLOUT_MINUTES)
        ):
            return condition.since
    return None


async def _errors(source: MetricsSource, bundle: EvidenceBundle) -> list[MetricFact]:
    facts: list[MetricFact] = []
    now = bundle.collected_at
    recent = [(w, at) for w in bundle.workloads if (at := rolled_out(w, now)) is not None]
    for workload, at in recent[:MAX_ROLLOUT_QUERIES]:
        if not _safe(workload.namespace, workload.name):
            continue
        services = [
            s.name
            for s in bundle.services
            if s.namespace == workload.namespace
            and s.selector
            and all(workload.labels.get(k) == v for k, v in s.selector.items())
            and _safe(s.name)
        ]
        for query in error_rate_queries(workload.namespace, workload.name, services):
            after = await source.instant(query, now)
            if not after.series or after.series[0].last is None:
                continue  # nobody counts requests this way here: try the next way
            before = await source.instant(query, at - timedelta(minutes=1))
            earlier = before.series[0].last if before.series else None
            facts.append(
                MetricFact(
                    kind="error_rate",
                    ref=workload.ref,
                    value=round(after.series[0].last, 4),
                    query=query,
                    details={
                        "before": round(earlier, 4) if earlier is not None else -1.0,
                        "rolled_out": at.isoformat(timespec="seconds"),
                    },
                )
            )
            break
    return facts


async def gather(source: MetricsSource, bundle: EvidenceBundle) -> list[MetricFact]:
    """Every fact the metrics give for this scan. A part that fails is left out and logged: a
    scan with a broken Prometheus is still a scan."""

    async def quiet(part: str, work: asyncio.Future[list[MetricFact]]) -> list[MetricFact]:
        try:
            return await work
        except MetricsError as exc:
            logger.info("Metrics ({}) left out: {}", part, exc)
        except Exception:
            logger.exception("Metrics ({}) failed", part)
        return []

    parts = {
        "throttling": _throttling(source, bundle),
        "memory": _memory(source, bundle),
        "errors": _errors(source, bundle),
    }
    tasks = [
        asyncio.ensure_future(quiet(name, asyncio.ensure_future(c))) for name, c in parts.items()
    ]
    done, pending = await asyncio.wait(tasks, timeout=EVIDENCE_TIMEOUT)
    for task in pending:
        task.cancel()
    return [fact for task in done for fact in task.result()]
