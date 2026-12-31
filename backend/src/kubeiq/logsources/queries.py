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
    cluster_field: str | None = None
    cluster_value: str | None = None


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
    if source.cluster_field and source.cluster_value:
        parts.append(f"{source.cluster_field}={logql_string(source.cluster_value)}")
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
    for stream in result:
        labels = stream.get("stream") or {}
        pod = str(labels.get(source.fields.pod) or query.pod)
        container = str(labels.get(source.fields.container) or query.container or "")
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
    if source.cluster_field and source.cluster_value:
        filters.append(_exactly(source.cluster_field, source.cluster_value))
    wanted = [fields.timestamp, fields.message, fields.namespace, fields.pod, fields.container]
    return {
        "size": query.limit + 1,
        "sort": [{fields.timestamp: {"order": "desc"}}],
        "_source": wanted + (["log"] if fields.message != "log" else []),
        "query": {"bool": {"filter": filters}},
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
    if not isinstance(value, str):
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
    lines: list[HistoryLine] = []
    for hit in hits:
        document = hit.get("_source") or {}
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
