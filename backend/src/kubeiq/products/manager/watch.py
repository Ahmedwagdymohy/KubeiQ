"""Live lists: watch a kind and tell the browser when it changed, in batches.

The browser refetches the list on each batch, so a crash-looping pod updates the table about
every quarter second instead of flickering on every event. Watches restart when the server ends
them or the resource version expires (410).

A watch stays open for as long as the page does, so it is treated like a followed log
(``tail.py``): the reader's access is asked again while it is open, and one person, and
everyone together, can hold only so many.
"""

import asyncio
import json
import threading
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any

from kubernetes.client import ApiClient
from loguru import logger

from kubeiq.clusters.kube import METADATA_LIST, lines, open_stream, request, resource_path

BATCH_SECONDS = 0.25
WATCH_SECONDS = 300
MAX_WATCHES = 96  # lists kept live at once, for everyone: each is a thread and a connection
MAX_WATCHES_EACH = 12  # and for one person: a few tabs with a list and a timeline each
RECHECK_SECONDS = 30.0  # how often an open watch asks whether its reader may still read
WATCH_ACCEPT = "application/json;as=PartialObjectMetadata;v=v1;g=meta.k8s.io,application/json"


def _version(api: ApiClient, path: str) -> str:
    body = request(api, "GET", path, query=[("limit", 1)], accept=METADATA_LIST)
    return str((body.get("metadata") or {}).get("resourceVersion") or "")


def _watch(api: ApiClient, path: str, emit: Any, stop: threading.Event) -> None:
    """Runs in a thread: one watch after another until stopped. ``emit(kind)`` per event."""
    version = ""
    while not stop.is_set():
        raw = None
        try:
            version = version or _version(api, path)
            raw = open_stream(
                api,
                path,
                query=[
                    ("watch", "true"),
                    ("resourceVersion", version),
                    ("allowWatchBookmarks", "true"),
                    ("timeoutSeconds", WATCH_SECONDS),
                ],
                accept=WATCH_ACCEPT,
            )
            for line in lines(raw):
                if stop.is_set():
                    break
                event = json.loads(line)
                kind = event.get("type")
                obj = event.get("object") or {}
                if kind == "ERROR":
                    version = ""  # usually 410 Gone: list again for a fresh version
                    break
                version = (obj.get("metadata") or {}).get("resourceVersion") or version
                if kind in ("ADDED", "MODIFIED", "DELETED"):
                    emit(kind)
        except Exception as exc:
            logger.debug("Watch on {} ended: {}", path, exc)
            version = ""
            stop.wait(2)
        finally:
            if raw is not None:
                raw.release_conn()


_open: dict[str, int] = {}
_open_lock = threading.Lock()


def _enter(user_id: str) -> str:
    """Take a place. "" when there is one, else whose limit was reached: "yours" or "all"."""
    with _open_lock:
        if _open.get(user_id, 0) >= MAX_WATCHES_EACH:
            return "yours"
        if sum(_open.values()) >= MAX_WATCHES:
            return "all"
        _open[user_id] = _open.get(user_id, 0) + 1
        return ""


def _leave(user_id: str) -> None:
    with _open_lock:
        left = _open.get(user_id, 0) - 1
        if left > 0:
            _open[user_id] = left
        else:
            _open.pop(user_id, None)


async def _still(allowed: Callable[[], Awaitable[bool]]) -> bool:
    """A check that fails counts as no: the watch closes and the list goes on without it."""
    try:
        return await allowed()
    except Exception as exc:
        logger.warning("Checking who may still watch a list failed: {}", exc)
        return False


async def changes(
    api: ApiClient,
    group: str,
    version: str,
    resource: str,
    namespace: str | None,
    disconnected: Any,
    user_id: str = "",
    allowed: Callable[[], Awaitable[bool]] | None = None,
) -> AsyncIterator[dict[str, Any]]:
    """SSE events: "ready" once watching, then "change" batches with how many events came;
    "busy" when too many watches are open, "denied" when the reader may no longer read the kind.

    ``allowed`` is asked again every ``RECHECK_SECONDS``: a watch that was opened with the
    permission does not outlive it (a role that changed, a project left, a session ended)."""
    path = resource_path(group, version, resource, namespace)
    full = _enter(user_id)
    if full:
        yield {"event": "busy", "data": json.dumps({"limit": full})}
        return
    loop = asyncio.get_running_loop()
    queue: asyncio.Queue[str] = asyncio.Queue()
    stop = threading.Event()

    def emit(kind: str) -> None:
        loop.call_soon_threadsafe(queue.put_nowait, kind)

    next_check = time.monotonic() + RECHECK_SECONDS
    try:
        thread = threading.Thread(target=_watch, args=(api, path, emit, stop), daemon=True)
        thread.start()
        yield {"event": "ready", "data": "{}"}
        while not await disconnected():
            if allowed is not None and time.monotonic() >= next_check:
                if not await _still(allowed):
                    yield {"event": "denied", "data": "{}"}
                    return
                next_check = time.monotonic() + RECHECK_SECONDS
            try:
                await asyncio.wait_for(queue.get(), timeout=min(5, RECHECK_SECONDS))
            except TimeoutError:
                continue
            await asyncio.sleep(BATCH_SECONDS)
            count = 1
            while not queue.empty():
                queue.get_nowait()
                count += 1
            yield {"event": "change", "data": json.dumps({"events": count})}
    finally:
        stop.set()
        _leave(user_id)
