"""The model's metric tools (ADR 0042): bounded, read-only, and inside what the scan may read.

``workload_metrics`` asks a fixed question about one namespace, so it is safe for any scope.
``query_metrics`` takes PromQL, which can name any namespace, so it exists only when the scan
covers the whole cluster.
"""

import json
import re
from typing import Any, Protocol

from kubeiq.agent.tools import MAX_OUTPUT_CHARS, _spec
from kubeiq.metrics.client import MetricsSource
from kubeiq.metrics.models import MetricsError, QueryResult
from kubeiq.metrics.service import window

_NAME = re.compile(r"^[a-z0-9]([-a-z0-9.]*[a-z0-9])?$")
MAX_MINUTES = 24 * 60
_SHOWN_POINTS = 12  # per series, evenly spread: a model reads a shape, not a chart

# What ``workload_metrics`` can be asked for. ``{sel}`` is the namespace and pod matcher.
QUESTIONS: dict[str, tuple[str, str]] = {
    "cpu": (
        "CPU used, in cores",
        "sum by (pod, container) (rate(container_cpu_usage_seconds_total{{{sel}}}[5m]))",
    ),
    "memory": (
        "Memory in use (working set), in bytes",
        "max by (pod, container) (container_memory_working_set_bytes{{{sel}}})",
    ),
    "throttling": (
        "Share of CPU periods in which the container was throttled (0 to 1)",
        "sum by (pod, container) (rate(container_cpu_cfs_throttled_periods_total{{{sel}}}[5m]))"
        " / sum by (pod, container) (rate(container_cpu_cfs_periods_total{{{sel}}}[5m]))",
    ),
    "restarts": (
        "Container restarts counted so far (needs kube-state-metrics)",
        "max by (pod, container) (kube_pod_container_status_restarts_total{{{sel_ksm}}})",
    ),
    "network_errors": (
        "Network packets dropped or in error per second",
        "sum by (pod) (rate(container_network_receive_errors_total{{{sel_pod}}}[5m])"
        " + rate(container_network_transmit_errors_total{{{sel_pod}}}[5m])"
        " + rate(container_network_receive_packets_dropped_total{{{sel_pod}}}[5m])"
        " + rate(container_network_transmit_packets_dropped_total{{{sel_pod}}}[5m]))",
    ),
}

WORKLOAD_METRICS = _spec(
    "workload_metrics",
    "History of one measure for the pods of a workload, from the cluster's metrics: cpu, memory, "
    "throttling (CPU limit too low), restarts, network_errors. Use it to see when something "
    "started, whether memory grows, or whether a CPU limit holds the app back.",
    {
        "namespace": {"type": "string", "description": "Kubernetes namespace"},
        "pod_prefix": {
            "type": "string",
            "description": "Start of the pod names, usually the workload name, e.g. 'web'",
        },
        "what": {"type": "string", "enum": sorted(QUESTIONS)},
        "minutes": {"type": "integer", "default": 60, "description": "How far back, up to 1440"},
    },
    ["namespace", "pod_prefix", "what"],
)
QUERY_METRICS = _spec(
    "query_metrics",
    "Run one PromQL query against the cluster's metrics, over the last minutes. Results are cut "
    "to 50 series. Prefer workload_metrics; use this for app or ingress metrics.",
    {
        "promql": {"type": "string"},
        "minutes": {"type": "integer", "default": 30, "description": "How far back, up to 1440"},
    },
    ["promql"],
)


class _Tools(Protocol):
    async def run(self, name: str, arguments: dict[str, Any]) -> str: ...


def specs(namespaces: set[str] | None) -> list[dict[str, Any]]:
    return [WORKLOAD_METRICS, QUERY_METRICS] if namespaces is None else [WORKLOAD_METRICS]


_REGEX_SPECIAL = set(r".+*?()[]{}|^$\\")


def regex_literal(text: str) -> str:
    r"""``text`` as it must be written inside a double-quoted PromQL string to match itself in
    a regex matcher. PromQL strings follow Go's rules: ``\\.`` there is the ``\.`` the regex
    needs, while a lone ``\.`` or ``\-`` is an unknown escape and the whole query is refused."""
    out = []
    for char in text:
        if char == "\\":
            out.append("\\" * 4)  # the regex needs two, and each is written as two
        elif char == "\n":
            out.append("\\n")
        elif char in _REGEX_SPECIAL:
            out.append("\\\\" + char)
        elif char == '"':
            out.append('\\"')
        else:
            out.append(char)
    return "".join(out)


def string_literal(text: str) -> str:
    """``text`` as it must be written inside a double-quoted PromQL string to be itself, for an
    exact matcher. Callers pass Kubernetes names, which need none of it; a query is still never
    built from text that could close its own string."""
    return text.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")


def build_query(what: str, namespace: str, pod_prefix: str, owner: str | None = None) -> str:
    """``owner``: "pod" for exactly that pod, "workload" for the pods a workload of that name
    makes (``name-...``). Without it, every pod whose name starts with the prefix."""
    _, template = QUESTIONS[what]
    name = regex_literal(pod_prefix)
    pods = {
        "pod": f'pod="{string_literal(pod_prefix)}"',
        "workload": f'pod=~"{name}-.*"',
    }.get(owner or "", f'pod=~"{name}.*"')
    inside = f'namespace="{string_literal(namespace)}"'
    return template.format(
        sel=f'{inside},{pods},container!="",container!="POD"',
        sel_ksm=f"{inside},{pods}",
        sel_pod=f"{inside},{pods}",
    )


def render(result: QueryResult, unit: str | None = None) -> str:
    """A result a model can read in a few hundred tokens: each series thinned to a dozen points,
    with its lowest, highest and latest value."""
    series = []
    for s in result.series:
        values = [v for _, v in s.points]
        if not values:
            continue
        every = max(1, len(s.points) // _SHOWN_POINTS)
        shown = s.points[::every][-_SHOWN_POINTS:]
        series.append(
            {
                "labels": s.labels,
                "min": round(min(values), 4),
                "max": round(max(values), 4),
                "latest": round(values[-1], 4),
                "points_oldest_first": [[int(at), round(v, 4)] for at, v in shown],
            }
        )
    out: dict[str, Any] = {"query": result.query, "series": series}
    if unit:
        out["unit"] = unit
    if not series:
        out["note"] = "No data: the metric does not exist here, or nothing matched"
    if result.truncated:
        out["note"] = "More than 50 series matched; only the first 50 are shown. Narrow the query"
    text = json.dumps(out, indent=1)
    return text if len(text) <= MAX_OUTPUT_CHARS else text[:MAX_OUTPUT_CHARS] + "\n... (truncated)"


class MetricTools:
    """Adds the metric tools to ``tools``. ``namespaces``: what the scan may read (None: all)."""

    def __init__(self, tools: _Tools, source: MetricsSource, namespaces: set[str] | None) -> None:
        self.tools = tools
        self.source = source
        self.namespaces = namespaces

    async def run(self, name: str, arguments: dict[str, Any]) -> str:
        if name not in ("workload_metrics", "query_metrics"):
            return await self.tools.run(name, arguments)
        try:
            if name == "workload_metrics":
                return await self._workload(**arguments)
            return await self._query(**arguments)
        except TypeError as exc:
            return f"error: invalid arguments for {name}: {exc}"
        except MetricsError as exc:
            return f"error: {exc}"
        except Exception as exc:
            return f"error: {type(exc).__name__}"

    async def _workload(self, namespace: str, pod_prefix: str, what: str, minutes: int = 60) -> str:
        if self.namespaces is not None and namespace not in self.namespaces:
            return "error: you may not read that namespace"
        if what not in QUESTIONS:
            return f"error: what must be one of {', '.join(sorted(QUESTIONS))}"
        if not _NAME.fullmatch(str(namespace)) or not _NAME.fullmatch(str(pod_prefix)):
            return "error: namespace and pod_prefix must be Kubernetes names"
        start, end = window(_minutes(minutes))
        query = build_query(what, namespace, pod_prefix)
        return render(await self.source.range(query, start, end), QUESTIONS[what][0])

    async def _query(self, promql: str, minutes: int = 30) -> str:
        if self.namespaces is not None:
            return "error: free queries are for scans of the whole cluster. Use workload_metrics"
        start, end = window(_minutes(minutes))
        return render(await self.source.range(str(promql), start, end))


def _minutes(value: Any) -> int:
    try:
        return max(5, min(int(value), MAX_MINUTES))
    except (TypeError, ValueError):
        return 60
