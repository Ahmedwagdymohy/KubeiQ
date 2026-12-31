"""Aggregated log tailing: the pods of a workload or a label selector, followed as one stream.

One reader thread per container keeps the newest lines in a small buffer. The merger empties
every buffer on each tick and sends the lines in time order. Everything is bounded: the pods
followed at once, the lines and bytes a buffer holds (a noisy pod loses its oldest lines, and
the count is reported), the length of a line, and the lines waiting to be put in order. The
pods are listed again every few seconds, so a rollout's new pods join and the old ones leave.
"""

import asyncio
import json
import re
import socket
import threading
import time
from collections import deque
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from kubernetes.client import ApiClient
from kubernetes.client.exceptions import ApiException
from loguru import logger

from kubeiq.clusters.errors import describe_error
from kubeiq.clusters.kube import open_stream, request, resource_path
from kubeiq.products.manager.resources import SELECTS_PODS, label_selector

MAX_PODS = 20  # pods followed at once
MAX_STREAMS = 40  # containers followed at once
MAX_LISTED = 200  # pods read from the cluster to choose from
MAX_TAIL = 500  # earlier lines per container
BUFFER_LINES = 500  # lines one container may have waiting
BUFFER_BYTES = 256_000  # and their size
MAX_LINE = 4_000  # characters of one line that are kept
MAX_PENDING = 5_000  # lines held back to be put in order
MAX_SESSIONS = 16  # views open at once, for everyone
MAX_SESSIONS_EACH = 2  # and for one person: it takes eight people to use up every place
RECHECK_SECONDS = 30.0  # how often an open view asks whether its reader may still read
TICK_SECONDS = 0.25
RECONCILE_SECONDS = 5.0
OPEN_GRACE_SECONDS = 3.0  # how long a stream that is still opening holds the others back
READ_TIMEOUT = 60.0  # a silent stream is reopened after this long
IDLE_TICKS = 2
FIRST_LINES_SECONDS = 0.75  # how long a stream that just opened may take to bring its lines
HOLD_ALL = -1

# What a label selector may hold. The API server checks the grammar; this keeps out anything else.
SELECTOR = r"^[A-Za-z0-9._/=!,() -]{1,500}$"

_STAMP = re.compile(r"^(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)(?:\.(\d{1,9}))?(Z|[+-]\d\d:\d\d)$")


def stamp_key(stamp: str) -> int | None:
    """A log line's timestamp in nanoseconds, or None when it is not one.

    Kubernetes drops trailing zeros from the fraction, so the text itself does not sort.
    """
    found = _STAMP.match(stamp)
    if not found:
        return None
    base, fraction, zone = found.groups()
    try:
        seconds = int(
            datetime.fromisoformat(base + ("+00:00" if zone == "Z" else zone)).timestamp()
        )
    except ValueError:
        return None
    return seconds * 1_000_000_000 + int((fraction or "").ljust(9, "0"))


@dataclass(frozen=True, order=True)
class Line:
    key: int
    pod: str = field(compare=False)
    container: str = field(compare=False)
    stamp: str = field(compare=False)
    text: str = field(compare=False)


def split_lines(raw: Any, limit: int = MAX_LINE * 4) -> Iterator[bytes]:
    """Lines of a streaming response as they arrive. A line longer than ``limit`` bytes is cut
    there and the rest of it is dropped, so one endless line cannot fill memory."""
    buffer = b""
    dropping = False
    for chunk in raw.stream(4096, decode_content=True):
        buffer += chunk
        while True:
            at = buffer.find(b"\n")
            if at < 0:
                break
            line, buffer = buffer[:at], buffer[at + 1 :]
            if dropping:
                dropping = False
            elif line.strip():
                yield line
        if dropping:
            buffer = b""
        elif len(buffer) > limit:
            yield buffer[:limit]
            buffer = b""
            dropping = True
    if buffer.strip() and not dropping:
        yield buffer


class Stream:
    """One container's log, followed in a thread. The newest lines wait in ``buffer``."""

    def __init__(
        self, api: ApiClient, namespace: str, pod: str, container: str, tail: int, uid: str = ""
    ) -> None:
        self.api = api
        self.namespace = namespace
        self.pod = pod
        self.container = container
        self.uid = uid
        self.tail = tail
        self.buffer: deque[Line] = deque()
        self.bytes = 0
        self.skipped = 0
        self.last_key: int | None = None  # the newest line read
        self.last_stamp = ""
        self.taken_key: int | None = None  # the newest line handed to the merger
        self.idle = 0  # ticks with nothing new
        self.opened_at = time.monotonic()
        self.connected = False
        self.connected_at = 0.0
        self.ended = False
        self.error = ""
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._raw: Any = None
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        self.ended = False
        self.connected = False
        self.error = ""
        self.opened_at = time.monotonic()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        """End the read now, also when it is waiting for a line."""
        self._stop.set()
        raw = self._raw
        if raw is None:
            return  # still connecting: the thread sees the flag and closes what it opened
        connection = getattr(raw, "_connection", None) or getattr(raw, "connection", None)
        sock = getattr(connection, "sock", None)
        try:
            if sock is not None:
                sock.shutdown(socket.SHUT_RDWR)  # wakes a read that is waiting
            else:
                raw.close()
        except Exception as exc:
            logger.debug("Stopping a log stream failed: {}", exc)

    def take(self) -> tuple[list[Line], int]:
        """Everything waiting, and how many lines were dropped since the last call."""
        with self._lock:
            lines, skipped = list(self.buffer), self.skipped
            self.buffer.clear()
            self.bytes = 0
            self.skipped = 0
        if lines:
            self.taken_key = lines[-1].key
            self.idle = 0
        else:
            self.idle += 1
        return lines, skipped

    def _query(self) -> list[tuple[str, Any]]:
        query: list[tuple[str, Any]] = [
            ("container", self.container),
            ("follow", "true"),
            ("timestamps", "true"),
        ]
        if self.last_stamp:  # opened again: only what came after the last line read
            query.append(("sinceTime", re.sub(r"\.\d+", "", self.last_stamp, count=1)))
        else:
            query.append(("tailLines", self.tail))
        return query

    def _run(self) -> None:
        path = resource_path("", "v1", "pods", self.namespace, self.pod) + "/log"
        resumed_from = self.last_key
        try:
            self._raw = open_stream(
                self.api, path, query=self._query(), accept="*/*", read_timeout=READ_TIMEOUT
            )
            self._connected()
            if self._stop.is_set():
                return
            for data in split_lines(self._raw):
                if self._stop.is_set():
                    break
                self._add(data.decode("utf-8", errors="replace"), resumed_from)
        except ApiException as exc:
            if not self._stop.is_set():
                self.error = describe_error(exc)
        except Exception as exc:
            # A read timeout on a silent container, or the socket closed by stop().
            logger.debug("Log stream of {}/{} ended: {}", self.pod, self.container, exc)
        finally:
            raw = self._raw
            if raw is not None:
                try:
                    raw.close()
                    raw.release_conn()
                except Exception as exc:
                    logger.debug("Closing a log stream failed: {}", exc)
            if not self.connected:
                self._connected()
            self.ended = True

    def _connected(self) -> None:
        self.connected_at = time.monotonic()
        self.connected = True

    def _add(self, text: str, resumed_from: int | None) -> None:
        stamp, _, rest = text.partition(" ")
        key = stamp_key(stamp)
        if key is None:  # not a timestamp: keep the line whole, in place
            stamp, rest, key = "", text, self.last_key or 0
        elif resumed_from is not None and key <= resumed_from:
            return  # sinceTime is by the second: these were read before
        if len(rest) > MAX_LINE:
            rest = rest[:MAX_LINE] + " …"
        line = Line(key, self.pod, self.container, stamp, rest.rstrip("\r"))
        size = len(rest)
        with self._lock:
            self.buffer.append(line)
            self.bytes += size
            while len(self.buffer) > BUFFER_LINES or self.bytes > BUFFER_BYTES:
                dropped = self.buffer.popleft()
                self.bytes -= len(dropped.text)
                self.skipped += 1
        self.last_key = max(key, self.last_key or 0)
        if stamp:
            self.last_stamp = stamp

    def holds(self, now: float) -> int | None:
        """What this stream lets the merger send: ``HOLD_ALL`` nothing yet, ``None`` everything,
        or the time up to which its lines are known."""
        if not self.connected:
            return None if now - self.opened_at > OPEN_GRACE_SECONDS else HOLD_ALL
        if self.ended and self.idle:
            return None
        if self.taken_key is None:
            # Connected with nothing read yet: its earlier lines are about to arrive.
            return HOLD_ALL if now - self.connected_at < FIRST_LINES_SECONDS else None
        return None if self.idle >= IDLE_TICKS else self.taken_key


class PodsError(Exception):
    """The pods could not be listed; the message is ready to show."""


@dataclass
class Target:
    """What to follow: a workload (its selector is read from the cluster) or a selector."""

    namespace: str
    group: str = ""
    version: str = "v1"
    resource: str = ""
    name: str = ""
    selector: str = ""
    container: str | None = None


def _started(status: dict[str, Any]) -> bool:
    state = status.get("state") or {}
    return "running" in state or "terminated" in state or bool(status.get("lastState"))


def _pod_status(item: dict[str, Any]) -> str:
    status = item.get("status") or {}
    if (item.get("metadata") or {}).get("deletionTimestamp"):
        return "Terminating"
    for found in (status.get("initContainerStatuses") or []) + (
        status.get("containerStatuses") or []
    ):
        waiting = (found.get("state") or {}).get("waiting")
        if waiting and waiting.get("reason"):
            return str(waiting["reason"])
    return str(status.get("phase") or "Unknown")


def list_pods(api: ApiClient, target: Target) -> tuple[list[dict[str, Any]], bool, str]:
    """(pods, whether there are more than were read, the selector used)."""
    selector = target.selector
    if not selector:
        if (target.group, target.resource) not in SELECTS_PODS:
            raise PodsError("Logs of several pods are not available for this kind")
        path = resource_path(
            target.group, target.version, target.resource, target.namespace, target.name
        )
        obj = request(api, "GET", path)
        selector = label_selector((obj.get("spec") or {}).get("selector"))
        if not selector:
            return [], False, ""
    listing = request(
        api,
        "GET",
        resource_path("", "v1", "pods", target.namespace),
        query=[("labelSelector", selector), ("limit", MAX_LISTED)],
    )
    more = bool((listing.get("metadata") or {}).get("continue"))
    return listing.get("items") or [], more, selector


def _containers(item: dict[str, Any], only: str | None) -> dict[str, bool]:
    """The containers of a pod that have written something (the ones that have started), and
    whether each is running now."""
    status = item.get("status") or {}
    if only:
        statuses = (status.get("initContainerStatuses") or []) + (
            status.get("containerStatuses") or []
        )
    else:
        statuses = status.get("containerStatuses") or []
    return {
        s["name"]: "running" in (s.get("state") or {})
        for s in statuses
        if _started(s) and (only is None or s.get("name") == only)
    }


@dataclass(frozen=True)
class _Want:
    uid: str
    running: bool


class Tail:
    """The streams of one view, kept in step with the pods that exist."""

    def __init__(self, api: ApiClient, target: Target, tail: int) -> None:
        self.api = api
        self.target = target
        self.tail = max(0, min(tail, MAX_TAIL))
        self.streams: dict[tuple[str, str], Stream] = {}
        self.pending: list[Line] = []
        self.first = True
        self.closed = False
        self._lock = threading.Lock()  # reconcile runs in a thread; close may come meanwhile

    def reconcile(self) -> dict[str, Any]:
        """List the pods, start and stop streams, and describe who is followed (blocking)."""
        items, more, selector = list_pods(self.api, self.target)
        items.sort(key=lambda item: item["metadata"]["name"])
        followed = {pod for pod, _ in self.streams}
        # The pods already followed stay; the rest fill the places left, by name.
        items.sort(key=lambda item: item["metadata"]["name"] not in followed)
        wanted: dict[tuple[str, str], _Want] = {}
        pods = []
        chosen = 0
        for item in items:
            name = item["metadata"]["name"]
            uid = str(item["metadata"].get("uid") or "")
            containers = _containers(item, self.target.container)
            room = chosen < MAX_PODS and len(wanted) + len(containers) <= MAX_STREAMS
            following = bool(containers) and room
            if following:
                chosen += 1
                wanted.update({(name, c): _Want(uid, on) for c, on in containers.items()})
            pods.append(
                {
                    "name": name,
                    "status": _pod_status(item),
                    "containers": list(containers) if following else [],
                    "following": following,
                    "waiting": not containers,
                }
            )
        with self._lock:
            if not self.closed:
                self._apply(wanted)
        pods.sort(key=lambda p: (not p["following"], p["name"]))
        errors = sorted({s.error for s in self.streams.values() if s.error})
        return {
            "pods": pods,
            "total": len(items),
            "more": more,
            "followed": chosen,
            "limit": MAX_PODS,
            "selector": selector,
            "error": errors[0] if errors else "",
        }

    def _apply(self, wanted: dict[tuple[str, str], _Want]) -> None:
        for key in [
            k for k in self.streams if k not in wanted or self.streams[k].uid != wanted[k].uid
        ]:
            # Gone, or a new pod with the same name (a StatefulSet's). What it wrote in the last
            # moment before it went can be missing.
            self.streams.pop(key).stop()
        for key, want in wanted.items():
            stream = self.streams.get(key)
            if stream is None:
                # Pods that join later start from their first line; the first ones from the tail.
                tail = self.tail if self.first else MAX_TAIL
                stream = self.streams[key] = Stream(
                    self.api, self.target.namespace, key[0], key[1], tail, want.uid
                )
                stream.start()
            elif stream.ended and want.running and not stream._stop.is_set():
                # The container restarted, or a silent read timed out. One that has finished
                # was read to its end and is left alone.
                stream.start()
        self.first = False

    def drain(self) -> tuple[list[Line], list[dict[str, Any]]]:
        """The lines ready to send, in order, and which containers lost lines."""
        skipped = []
        with self._lock:
            streams = list(self.streams.values())
        for stream in streams:
            lines, lost = stream.take()
            self.pending.extend(lines)
            if lost:
                skipped.append({"pod": stream.pod, "container": stream.container, "lines": lost})
        self.pending.sort()
        send, self.pending = _split(streams, self.pending, time.monotonic())
        return send, skipped

    def close(self) -> None:
        with self._lock:
            self.closed = True
            for stream in self.streams.values():
                stream.stop()
            self.streams.clear()
        self.pending.clear()


def _split(streams: list[Stream], pending: list[Line], now: float) -> tuple[list[Line], list[Line]]:
    """(lines to send, lines to hold) from lines already in time order.

    Each stream is in order by itself. A line is sent once no stream that is still talking could
    bring an earlier one; streams that went quiet hold nobody back.
    """
    limit: int | None = None
    for stream in streams:
        held = stream.holds(now)
        if held == HOLD_ALL:
            limit = HOLD_ALL
            break
        if held is not None:
            limit = held if limit is None else min(limit, held)
    if limit is None:
        return pending, []
    cut = 0
    while cut < len(pending) and pending[cut].key <= limit:
        cut += 1
    cut = max(cut, len(pending) - MAX_PENDING)
    return pending[:cut], pending[cut:]


_sessions: dict[str, int] = {}
_sessions_lock = threading.Lock()


def _enter(user_id: str) -> str:
    """Take a place. "" when there is one, else whose limit was reached: "yours" or "all"."""
    with _sessions_lock:
        if _sessions.get(user_id, 0) >= MAX_SESSIONS_EACH:
            return "yours"
        if sum(_sessions.values()) >= MAX_SESSIONS:
            return "all"
        _sessions[user_id] = _sessions.get(user_id, 0) + 1
        return ""


def _leave(user_id: str) -> None:
    with _sessions_lock:
        left = _sessions.get(user_id, 0) - 1
        if left > 0:
            _sessions[user_id] = left
        else:
            _sessions.pop(user_id, None)


async def _still(allowed: Callable[[], Awaitable[bool]]) -> bool:
    """A check that fails counts as no: the view closes and the reader can open it again."""
    try:
        return await allowed()
    except Exception as exc:
        logger.warning("Checking who may still read a log view failed: {}", exc)
        return False


def _line(line: Line) -> dict[str, str]:
    return {"p": line.pod, "c": line.container, "t": line.stamp, "m": line.text}


async def follow(
    api: ApiClient,
    target: Target,
    tail: int,
    user_id: str,
    disconnected: Callable[[], Awaitable[bool]],
    allowed: Callable[[], Awaitable[bool]] | None = None,
) -> AsyncIterator[dict[str, Any]]:
    """SSE events: "pods" when who is followed changes, "lines" batches in time order, "busy"
    when too many views are open, "denied" when the reader may no longer read these logs.
    Every stream is closed when the client leaves.

    ``allowed`` is asked again every ``RECHECK_SECONDS``: a view that was opened with the
    permission does not outlive it (a role that changed, a project left, a session ended)."""
    full = _enter(user_id)
    if full:
        yield {"event": "busy", "data": json.dumps({"limit": full, "most": MAX_SESSIONS_EACH})}
        return
    view = Tail(api, target, tail)
    last_pods = ""
    next_reconcile = 0.0
    next_check = time.monotonic() + RECHECK_SECONDS
    # Listing the pods can take seconds on a slow cluster; the lines keep flowing meanwhile.
    listing: asyncio.Task[dict[str, Any]] | None = None
    try:
        while not await disconnected():
            if allowed is not None and time.monotonic() >= next_check:
                if not await _still(allowed):
                    yield {"event": "denied", "data": "{}"}
                    return
                next_check = time.monotonic() + RECHECK_SECONDS
            if listing is None and time.monotonic() >= next_reconcile:
                listing = asyncio.create_task(asyncio.to_thread(view.reconcile))
            if listing is not None and listing.done():
                try:
                    state = listing.result()
                except PodsError as exc:
                    state = {"pods": [], "total": 0, "followed": 0, "error": str(exc)}
                except Exception as exc:
                    # A failed list: the streams that run are left alone.
                    state = {"pods": [], "total": 0, "followed": 0, "error": describe_error(exc)}
                listing = None
                next_reconcile = time.monotonic() + RECONCILE_SECONDS
                text = json.dumps(state, sort_keys=True)
                if text != last_pods:
                    last_pods = text
                    yield {"event": "pods", "data": text}
            send, skipped = view.drain()
            if send or skipped:
                payload = {"lines": [_line(line) for line in send], "skipped": skipped}
                yield {"event": "lines", "data": json.dumps(payload)}
            await asyncio.sleep(TICK_SECONDS)
    finally:
        if listing is not None:
            listing.cancel()  # its thread ends by itself; a closed view starts no stream
        view.close()
        _leave(user_id)
