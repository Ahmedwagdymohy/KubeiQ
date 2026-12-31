"""A log store on 127.0.0.1 that speaks enough of Loki's and Elasticsearch's HTTP APIs to be
asked the way KubeiQ asks: ``/loki/api/v1/query_range``, ``/loki/api/v1/labels`` and ``_search``.

It understands the queries for real (a LogQL stream selector, a bool filter of term, prefix and
range), so a query that is built wrongly finds nothing here either.
"""

import json
import re
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, urlsplit

_MATCHER = re.compile(r'\s*([A-Za-z_][A-Za-z0-9_]*)(=~|=)"((?:[^"\\]|\\.)*)"\s*(,|$)')


def _unquote(text: str) -> str:
    return re.sub(r"\\(.)", lambda m: "\n" if m.group(1) == "n" else m.group(1), text)


def selector(query: str) -> list[tuple[str, str, str]]:
    """``{a="b", c=~"d.*"}`` as (label, operator, value). Raises ``ValueError`` when it is more
    than a plain stream selector, which is all KubeiQ may send."""
    if not (query.startswith("{") and query.endswith("}")):
        raise ValueError(query)
    rest, found = query[1:-1], []
    while rest:
        match = _MATCHER.match(rest)
        if not match:
            raise ValueError(query)
        found.append((match.group(1), match.group(2), _unquote(match.group(3))))
        rest = rest[match.end() :]
    return found


@dataclass
class Entry:
    at: int  # nanoseconds
    labels: dict[str, str]
    text: str


@dataclass
class Request:
    method: str
    path: str
    query: dict[str, str]
    headers: dict[str, str]
    body: Any = None


@dataclass
class LogStore:
    kind: str = "loki"  # or "elasticsearch"
    entries: list[Entry] = field(default_factory=list)
    requests: list[Request] = field(default_factory=list)
    url: str = ""
    # How it guards itself, and how it misbehaves.
    authorization: str | None = None  # the header it wants
    tenant: str | None = None
    redirect_to: str | None = None
    status: int | None = None  # answer everything with this status
    raw: bytes | None = None  # answer everything with this body
    keyword_only: bool = False  # documents: names are whole only under ".keyword"
    # Loki, as seen on 3.3 when a range crosses its query split: over the limit, each stream
    # gives its newest lines, but the streams are not cut at the same moment.
    uneven: bool = False

    def add(self, at: int, text: str, **labels: str) -> None:
        self.entries.append(Entry(at, labels, text))

    # ----- Loki -----

    def _loki(self, request: Request) -> tuple[int, Any]:
        if request.path.endswith("/labels"):
            names = sorted({name for entry in self.entries for name in entry.labels})
            return 200, {"status": "success", "data": names}
        values = re.fullmatch(r".*/loki/api/v1/label/([A-Za-z_][A-Za-z0-9_]*)/values", request.path)
        if values:
            found = {e.labels[values.group(1)] for e in self.entries if values.group(1) in e.labels}
            return 200, {"status": "success", "data": sorted(found)}
        if not request.path.endswith("/loki/api/v1/query_range"):
            return 404, "404 page not found"
        try:
            matchers = selector(request.query["query"])
        except (ValueError, KeyError):
            return 400, "parse error : syntax error: unexpected IDENTIFIER"
        start, end = int(request.query["start"]), int(request.query["end"])
        limit = int(request.query.get("limit", "100"))

        def fits(entry: Entry) -> bool:
            for name, operator, value in matchers:
                have = entry.labels.get(name, "")
                if operator == "=" and have != value:
                    return False
                if operator == "=~" and not re.fullmatch(value, have):
                    return False
            return start <= entry.at < end

        found = sorted((e for e in self.entries if fits(e)), key=lambda e: e.at, reverse=True)
        if self.uneven and len(found) > limit:
            # The streams with the fewest lines come back whole, the rest fill what is left.
            by_stream: dict[str, list[Entry]] = {}
            for entry in found:
                by_stream.setdefault(json.dumps(entry.labels, sort_keys=True), []).append(entry)
            found = [e for group in sorted(by_stream.values(), key=len) for e in group]
        streams: dict[str, dict[str, Any]] = {}
        for entry in found[:limit]:
            key = json.dumps(entry.labels, sort_keys=True)
            stream = streams.setdefault(key, {"stream": entry.labels, "values": []})
            stream["values"].append([str(entry.at), entry.text])
        return 200, {
            "status": "success",
            "data": {"resultType": "streams", "result": list(streams.values())},
        }

    # ----- Elasticsearch -----

    def _document(self, entry: Entry) -> dict[str, Any]:
        document: dict[str, Any] = {"@timestamp": entry.at // 1_000_000, "message": entry.text}
        for name, value in entry.labels.items():
            node = document
            *parents, last = name.split(".")
            for parent in parents:
                node = node.setdefault(parent, {})
            node[last] = value
        return document

    def _value(self, entry: Entry, name: str) -> Any:
        if name == "@timestamp":
            return entry.at // 1_000_000
        if self.keyword_only:
            # Analysed text: the whole value is only under ".keyword".
            return (
                entry.labels.get(name.removesuffix(".keyword"))
                if name.endswith(".keyword")
                else None
            )
        return entry.labels.get(name)

    def _matches(self, entry: Entry, clause: dict[str, Any]) -> bool:
        [(how, what)] = clause.items()
        if how == "bool":
            should = what.get("should") or []
            return all(self._matches(entry, c) for c in what.get("filter") or []) and (
                not should or any(self._matches(entry, c) for c in should)
            )
        [(name, value)] = what.items()
        have = self._value(entry, name)
        if how == "term":
            return bool(have == value)
        if how == "prefix":
            return isinstance(have, str) and have.startswith(value)
        if how == "range":
            if value.get("gte") == "now-24h":
                return True
            return bool(value["gte"] <= have <= value["lte"])
        raise ValueError(how)

    def _search(self, request: Request) -> tuple[int, Any]:
        if not request.path.endswith("/_search"):
            return 404, {"error": "no handler found"}
        index = request.path.strip("/").split("/")[-2]
        if index == "missing-*":
            return 200, {"hits": {"hits": []}}
        body = request.body or {}
        found = [e for e in self.entries if self._matches(entry=e, clause=body["query"])]
        found.sort(key=lambda e: e.at, reverse=True)
        if "aggs" in body:
            name = body["aggs"]["values"]["terms"]["field"]
            if self.keyword_only and not name.endswith(".keyword"):
                return 400, {"error": {"reason": "Text fields are not optimised for aggregations"}}
            counts: dict[str, int] = {}
            for entry in found:
                value = self._value(entry, name)
                if value is not None:
                    counts[value] = counts.get(value, 0) + 1
            most = body["aggs"]["values"]["terms"]["size"]
            top = sorted(counts, key=lambda v: -counts[v])[:most]
            buckets = [{"key": v, "doc_count": counts[v]} for v in top]
            return 200, {"hits": {"hits": []}, "aggregations": {"values": {"buckets": buckets}}}
        hits = [{"_source": self._document(e)} for e in found[: body.get("size", 10)]]
        return 200, {"hits": {"hits": hits}}

    # ----- HTTP -----

    def answer(self, request: Request) -> tuple[int, dict[str, str], bytes]:
        self.requests.append(request)
        if self.redirect_to:
            return 302, {"Location": self.redirect_to + request.path}, b""
        if self.authorization and request.headers.get("authorization") != self.authorization:
            return 401, {}, b'{"error": "wrong credentials"}'
        if self.tenant and request.headers.get("x-scope-orgid") != self.tenant:
            return 401, {}, b"no org id"
        if self.raw is not None:
            return self.status or 200, {}, self.raw
        if self.status:
            return self.status, {}, b'{"message": "it failed"}'
        status, data = self._loki(request) if self.kind == "loki" else self._search(request)
        body = data.encode() if isinstance(data, str) else json.dumps(data).encode()
        return status, {"Content-Type": "application/json"}, body


@contextmanager
def serve(store: LogStore) -> Iterator[LogStore]:
    """Run the store on a free port of 127.0.0.1 for the length of a test."""

    class Handler(BaseHTTPRequestHandler):
        def _handle(self) -> None:
            parts = urlsplit(self.path)
            length = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(length) if length else b""
            request = Request(
                method=self.command,
                path=parts.path,
                query={k: v[0] for k, v in parse_qs(parts.query).items()},
                headers={k.lower(): v for k, v in self.headers.items()},
                body=json.loads(raw) if raw else None,
            )
            status, headers, body = store.answer(request)
            self.send_response(status)
            for name, value in headers.items():
                self.send_header(name, value)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        do_GET = do_POST = _handle  # noqa: N815

        def log_message(self, *_: Any) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    store.url = f"http://127.0.0.1:{server.server_address[1]}"
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield store
    finally:
        server.shutdown()
        server.server_close()
