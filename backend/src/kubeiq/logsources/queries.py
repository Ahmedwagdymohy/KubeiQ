"""The requests KubeiQ sends to a log store, and how it reads the answers.

KubeiQ writes every query itself from values it checked (``models.HistoryQuery``, the source's
field names). Nothing a user or a model typed is passed through as LogQL or query DSL. Loki's
query is text, so values are escaped as LogQL strings; a document query is JSON, built as data.
Only the public HTTP APIs are used (``/loki/api/v1/query_range``, ``_search``): no vendor code.
"""

import json
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from urllib.parse import quote, urlencode

from kubeiq.logsources.models import Fields, HistoryLine, HistoryQuery

MAX_LINE = 4_000  # characters of one line that are kept
SERVER_SECONDS = 8  # what the store is told to stop after


@dataclass(frozen=True)
class Request:
    method: str
    path: str  # added to the source's address
    body: bytes | None = None


@dataclass(frozen=True)
class Source:
    """The part of a saved source that shapes a query."""

    kind: str
    fields: Fields
    index: str | None = None
    # The label that tells clusters apart, and its value for the cluster that is asked about.
    cluster_field: str | None = None
    cluster_value: str | None = None

    def cluster(self) -> tuple[str, str] | None:
        """(label, value) every read is narrowed to, or None for a store of one cluster.
        ``ValueError`` for a label with no usable value: such a source is never asked."""
        if not self.cluster_field:
            return None
        value = self.cluster_value
        if not value or not isinstance(value, str) or not value.isprintable():
            raise ValueError("no value for the cluster's label")
        return self.cluster_field, value


def nanos(moment: datetime) -> int:
    whole = moment.astimezone(UTC)
    return int(whole.timestamp()) * 1_000_000_000 + whole.microsecond * 1_000


# ---------- Loki ----------


def logql_string(value: str) -> str:
    """``value`` as a LogQL string in double quotes."""
    escaped = value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")
    return f'"{escaped}"'


_LOKI_LABEL = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,127}$")


def loki_selector(source: Source, query: HistoryQuery) -> str:
    fields = source.fields
    names = [fields.namespace, fields.pod, fields.container, source.cluster_field]
    if not all(_LOKI_LABEL.match(name) for name in names if name):
        raise ValueError("not a Loki label")  # checked on saving; never trusted from the database
    parts = [f"{fields.namespace}={logql_string(query.namespace)}"]
    if query.prefix:
        # A regular expression inside a string: escape for the expression, then for the string.
        parts.append(f"{fields.pod}=~{logql_string(re.escape(query.pod) + '.*')}")
    else:
        parts.append(f"{fields.pod}={logql_string(query.pod)}")
    if query.container:
        parts.append(f"{fields.container}={logql_string(query.container)}")
    cluster = source.cluster()
    if cluster:
        parts.append(f"{cluster[0]}={logql_string(cluster[1])}")
    return "{" + ", ".join(parts) + "}"


def loki_request(
    source: Source,
    query: HistoryQuery,
    *,
    after: int | None = None,
    before: int | None = None,
    limit: int | None = None,
) -> Request:
    """``after``, ``before`` (nanoseconds) and ``limit`` narrow a read that is asked in parts."""
    params = {
        "query": loki_selector(source, query),
        "start": str(nanos(query.start) if after is None else after),
        "end": str(nanos(query.end) if before is None else before),  # Loki leaves the end out
        "limit": str((limit or query.limit) + 1),  # one more tells whether there were more
        "direction": "backward",  # the newest lines of the range
    }
    return Request("GET", "/loki/api/v1/query_range?" + urlencode(params))


def loki_streams(body: bytes, source: Source, query: HistoryQuery) -> list[list[HistoryLine]]:
    """The lines of a ``query_range`` answer, stream by stream. ``ValueError`` when it is not one.

    Loki answers with one stream per set of labels, and since 3.0 also per detected level.
    """
    data = json.loads(body)
    result = data["data"]["result"]
    if data["data"].get("resultType") != "streams" or not isinstance(result, list):
        raise ValueError("not log lines")
    streams: list[list[HistoryLine]] = []
    cluster = source.cluster()
    for stream in result:
        labels = stream.get("stream")
        if not isinstance(labels, dict):
            continue
        if cluster and labels.get(cluster[0]) != cluster[1]:
            continue  # never another cluster's lines, whatever the store answered
        # Nor another namespace's or pod's: the labels of the answer are checked, not trusted.
        pod = labels.get(source.fields.pod)
        if labels.get(source.fields.namespace) != query.namespace or not isinstance(pod, str):
            continue
        if pod != query.pod and not (query.prefix and pod.startswith(query.pod)):
            continue
        container = str(labels.get(source.fields.container) or "")
        if query.container and container != query.container:
            continue
        lines = [
            _line(int(value[0]), pod, container, str(value[1]))
            for value in stream.get("values") or []
        ]
        if lines:
            streams.append(lines)
    return streams


def loki_labels_request(start: datetime, end: datetime) -> Request:
    params = {"start": str(nanos(start)), "end": str(nanos(end))}
    return Request("GET", "/loki/api/v1/labels?" + urlencode(params))


def loki_values_request(label: str, start: datetime, end: datetime) -> Request:
    """The values one label has. The label goes into the path, so it must be a plain one."""
    if not _LOKI_LABEL.match(label):
        raise ValueError("not a Loki label")
    params = {"start": str(nanos(start)), "end": str(nanos(end))}
    return Request("GET", f"/loki/api/v1/label/{label}/values?" + urlencode(params))


# ---------- Elasticsearch and OpenSearch ----------


def _exactly(field: str, value: str, prefix: bool = False) -> dict[str, Any]:
    """Match a name as a whole. Stores that index text twice keep the whole value under
    ``.keyword``; asking both finds it either way, and the answer is checked again here."""
    how = "prefix" if prefix else "term"
    return {
        "bool": {
            "should": [{how: {field: value}}, {how: {f"{field}.keyword": value}}],
            "minimum_should_match": 1,
        }
    }


def search_body(source: Source, query: HistoryQuery) -> dict[str, Any]:
    fields = source.fields
    filters: list[dict[str, Any]] = [
        _exactly(fields.namespace, query.namespace),
        _exactly(fields.pod, query.pod, query.prefix),
        {
            "range": {
                fields.timestamp: {
                    "gte": nanos(query.start) // 1_000_000,
                    "lte": nanos(query.end) // 1_000_000,
                    "format": "epoch_millis",
                }
            }
        },
    ]
    if query.container:
        filters.append(_exactly(fields.container, query.container))
    wanted = [fields.timestamp, fields.message, fields.namespace, fields.pod, fields.container]
    cluster = source.cluster()
    if cluster:
        filters.append(_exactly(*cluster))
        wanted.append(cluster[0])
    return {
        "size": query.limit + 1,
        "sort": [{fields.timestamp: {"order": "desc"}}],
        "_source": wanted + (["log"] if fields.message != "log" else []),
        "query": {"bool": {"filter": filters}},
        "track_total_hits": False,
        "timeout": f"{SERVER_SECONDS}s",
    }


def values_body(field: str, timestamp: str, most: int) -> dict[str, Any]:
    """Which values a field had in the last 24 hours, the most common first."""
    return {
        "size": 0,
        "query": {"range": {timestamp: {"gte": "now-24h"}}},
        "aggs": {"values": {"terms": {"field": field, "size": most}}},
        "track_total_hits": False,
        "timeout": f"{SERVER_SECONDS}s",
    }


def search_request(source: Source, body: dict[str, Any]) -> Request:
    index = quote(source.index or "", safe="*,")
    path = f"/{index}/_search?ignore_unavailable=true&allow_no_indices=true"
    return Request("POST", path, json.dumps(body).encode())


def dig(document: Any, field: str) -> Any:
    """A field by its dotted name, whether the document nests it or names it flat."""
    if isinstance(document, dict) and field in document:
        return document[field]
    for part in field.split("."):
        if not isinstance(document, dict) or part not in document:
            return None
        document = document[part]
    return document


def _when(value: Any) -> int | None:
    if isinstance(value, int | float) and not isinstance(value, bool):
        return int(value * 1_000_000)  # epoch milliseconds
    if not isinstance(value, str) or len(value) > 64:  # the store's text: short, or not a time
        return None
    found = re.match(
        r"^(\d{4}-\d\d-\d\d[T ]\d\d:\d\d:\d\d)(?:[.,](\d{1,9}))?(Z|[+-]\d\d:?\d\d)?$", value
    )
    if not found:
        return None
    base, fraction, zone = found.groups()
    zone = "+00:00" if zone in (None, "Z") else zone if ":" in zone else f"{zone[:3]}:{zone[3:]}"
    try:
        whole = datetime.fromisoformat(base.replace(" ", "T") + zone)
    except ValueError:
        return None
    return int(whole.timestamp()) * 1_000_000_000 + int((fraction or "").ljust(9, "0"))


def search_lines(body: bytes, source: Source, query: HistoryQuery) -> list[HistoryLine]:
    """The lines of a ``_search`` answer. ``ValueError`` when it is not one."""
    data = json.loads(body)
    hits = data["hits"]["hits"]
    if not isinstance(hits, list):
        raise ValueError("not search hits")
    fields = source.fields
    cluster = source.cluster()
    lines: list[HistoryLine] = []
    for hit in hits:
        document = hit.get("_source") or {}
        if cluster and dig(document, cluster[0]) != cluster[1]:
            continue  # analysed text matches loosely: "prod" also finds "prod-eu"
        pod = dig(document, fields.pod)
        namespace = dig(document, fields.namespace)
        container = dig(document, fields.container)
        # The store matched loosely (analysed text); only what really is this pod is kept.
        if namespace != query.namespace or not isinstance(pod, str):
            continue
        if pod != query.pod and not (query.prefix and pod.startswith(query.pod)):
            continue
        if query.container and container != query.container:
            continue
        at = _when(dig(document, fields.timestamp))
        text = dig(document, fields.message)
        if text is None:
            text = dig(document, "log")
        if at is None or not isinstance(text, str):
            continue
        lines.append(_line(at, pod, str(container or ""), text))
    return lines


def _line(at: int, pod: str, container: str, text: str) -> HistoryLine:
    text = text.rstrip("\r\n")
    if len(text) > MAX_LINE:
        text = text[:MAX_LINE] + " …"
    return HistoryLine(at=at, pod=pod, container=container, text=text)


def stamp(at: int) -> str:
    """Nanoseconds as the timestamp Kubernetes writes before a log line."""
    whole = datetime.fromtimestamp(at // 1_000_000_000, UTC).strftime("%Y-%m-%dT%H:%M:%S")
    return f"{whole}.{at % 1_000_000_000:09d}Z"
