"""One PromQL query, bounded, over one of two paths (ADR 0042).

Only the HTTP API's two read endpoints are ever called: ``/api/v1/query`` and
``/api/v1/query_range``. There is no way from here to the admin API, to remote write or to any
other path.
"""

import asyncio
import json
import math
import time
from datetime import UTC, datetime
from typing import Any, Protocol
from urllib.parse import urlsplit, urlunsplit

import httpx
from kubernetes.client import ApiClient
from kubernetes.client.exceptions import ApiException

from kubeiq.clusters import kube
from kubeiq.core import addresses
from kubeiq.metrics.models import (
    MAX_POINTS,
    MAX_QUERY_CHARS,
    MAX_SERIES,
    MetricsConfig,
    MetricsError,
    QueryResult,
    Series,
)
from kubeiq.security.redaction import redact

TIMEOUT = 15.0  # seconds, ours; the endpoint is told a little less
MAX_BYTES = 8 * 1024 * 1024
_MAX_LABELS = 24
_MAX_LABEL_CHARS = 200


class MetricsSource(Protocol):
    """What the rest of KubeiQ uses. Phase 3 (Cluster Cost) depends on exactly this."""

    async def instant(self, query: str, at: datetime | None = None) -> QueryResult: ...

    async def range(
        self, query: str, start: datetime, end: datetime, step: float | None = None
    ) -> QueryResult: ...


class _Transport(Protocol):
    async def get(self, path: str, params: list[tuple[str, str]]) -> bytes: ...


def step_for(start: datetime, end: datetime, step: float | None) -> float:
    """A step that keeps a series under ``MAX_POINTS``, never finer than 15 seconds."""
    span = max((end - start).total_seconds(), 1.0)
    return float(max(step or 0.0, math.ceil(span / MAX_POINTS), 15.0))


class PromSource:
    def __init__(self, transport: _Transport) -> None:
        self._transport = transport

    async def instant(self, query: str, at: datetime | None = None) -> QueryResult:
        params = [("query", _checked(query)), ("timeout", f"{TIMEOUT - 3:.0f}s")]
        if at is not None:
            params.append(("time", f"{at.timestamp():.3f}"))
        return _parse(query, await self._transport.get("/api/v1/query", params))

    async def range(
        self, query: str, start: datetime, end: datetime, step: float | None = None
    ) -> QueryResult:
        if end <= start:
            raise MetricsError("The time range is empty")
        params = [
            ("query", _checked(query)),
            ("start", f"{start.timestamp():.3f}"),
            ("end", f"{end.timestamp():.3f}"),
            ("step", f"{step_for(start, end, step):.0f}"),
            ("timeout", f"{TIMEOUT - 3:.0f}s"),
        ]
        return _parse(query, await self._transport.get("/api/v1/query_range", params))


def _checked(query: str) -> str:
    query = query.strip()
    if not query:
        raise MetricsError("The query is empty")
    if len(query) > MAX_QUERY_CHARS:
        raise MetricsError(f"The query is longer than {MAX_QUERY_CHARS} characters")
    return query


def _parse(query: str, body: bytes) -> QueryResult:
    try:
        data = json.loads(body)
    except ValueError:
        raise MetricsError("The endpoint did not answer like a Prometheus API") from None
    if not isinstance(data, dict) or data.get("status") != "success":
        said = str(data.get("error", ""))[:300] if isinstance(data, dict) else ""
        raise MetricsError(redact(said) or "The endpoint refused the query")
    inner = data.get("data")
    if not isinstance(inner, dict):
        raise MetricsError("The endpoint did not answer like a Prometheus API")
    result, kind = inner.get("result"), inner.get("resultType")
    found: list[Series] = []
    if kind == "scalar" and isinstance(result, list) and len(result) == 2:
        result, kind = [{"metric": {}, "value": result}], "vector"
    if not isinstance(result, list) or kind not in ("vector", "matrix"):
        raise MetricsError("The query must give numbers over time (a vector or a matrix)")
    for item in result[:MAX_SERIES]:
        if not isinstance(item, dict):
            continue
        raw = item.get("values") if kind == "matrix" else [item.get("value")]
        points = [
            p for p in (_point(v) for v in (raw if isinstance(raw, list) else [])) if p is not None
        ]
        metric = item.get("metric")
        found.append(
            Series(
                labels=_labels(metric if isinstance(metric, dict) else {}),
                points=points[-MAX_POINTS:],
            )
        )
    noted = data.get("warnings")
    warnings = [redact(str(w))[:200] for w in (noted if isinstance(noted, list) else [])[:3]]
    return QueryResult(
        query=query, series=found, truncated=len(result) > MAX_SERIES, warnings=warnings
    )


def _point(value: Any) -> tuple[float, float] | None:
    try:
        at, number = float(value[0]), float(value[1])
    except (TypeError, ValueError, IndexError):
        return None
    return (at, number) if math.isfinite(number) else None


def _labels(metric: dict[str, Any]) -> dict[str, str]:
    """Label values are text somebody chose: masked like any other evidence, and cut."""
    return {
        str(name)[:80]: redact(str(value))[:_MAX_LABEL_CHARS]
        for name, value in list(metric.items())[:_MAX_LABELS]
    }


def _pinned(base: str, address: addresses.IPAddress) -> tuple[str, dict[str, str], dict[str, str]]:
    """The same URL with the checked IP in place of the name, plus what keeps it the same
    request: the Host header, and for HTTPS the name the certificate must be for."""
    parts = urlsplit(base)
    host = parts.hostname or ""
    literal = f"[{address}]" if address.version == 6 else str(address)
    where = literal if parts.port is None else f"{literal}:{parts.port}"
    named = host if parts.port is None else f"{host}:{parts.port}"
    extensions = {"sni_hostname": host} if parts.scheme == "https" else {}
    return urlunsplit((parts.scheme, where, parts.path, "", "")), {"Host": named}, extensions


class UrlTransport:
    """An address KubeiQ reaches itself. Which addresses it may be is ``addresses.may_call``'s
    answer (the private network on a self-hosted install, never cloud metadata). The request
    goes to the IP that was checked, and a redirect is refused instead of followed."""

    def __init__(
        self,
        config: MetricsConfig,
        secret: str | None,
        transport: httpx.AsyncBaseTransport | None = None,  # tests
    ) -> None:
        self._transport = transport
        self._base = str(config.url)
        self._headers = dict(config.headers)
        self._auth: httpx.Auth | None = None
        if config.auth == "bearer" and secret:
            self._headers["Authorization"] = f"Bearer {secret}"
        elif config.auth == "basic":
            self._auth = httpx.BasicAuth(config.username or "", secret or "")

    async def get(self, path: str, params: list[tuple[str, str]]) -> bytes:
        host = urlsplit(self._base).hostname or ""
        try:
            found = await asyncio.to_thread(addresses.may_call, self._base)
        except addresses.NotAllowedError:
            raise MetricsError(f"{host} is not an address a metrics endpoint can be at") from None
        except (OSError, ValueError):
            raise MetricsError(f"Could not find {host}") from None
        base, named, extensions = _pinned(self._base, found[0])
        try:
            # One limit for the whole read: httpx's own is for each step, and an endpoint that
            # sends a byte now and then would never pass it.
            async with (
                asyncio.timeout(TIMEOUT),
                httpx.AsyncClient(
                    timeout=TIMEOUT, follow_redirects=False, transport=self._transport
                ) as client,
                client.stream(
                    "GET",
                    base + path,
                    params=dict(params),
                    headers={**self._headers, **named},
                    auth=self._auth,
                    extensions=extensions,
                ) as response,
            ):
                if 300 <= response.status_code < 400:
                    raise MetricsError("The address redirects elsewhere. Use the final address")
                if response.status_code in (401, 403):
                    raise MetricsError("The endpoint refused the sign-in")
                if response.status_code == 404:
                    raise MetricsError("No Prometheus API at this address (404)")
                body = bytearray()
                async for chunk in response.aiter_bytes():
                    body += chunk
                    if len(body) > MAX_BYTES:
                        raise MetricsError("The answer is too large. Narrow the query")
                if response.status_code >= 500 and not body.lstrip().startswith(b"{"):
                    raise MetricsError(f"The endpoint answered {response.status_code}")
                return bytes(body)
        except (httpx.TimeoutException, TimeoutError):
            raise MetricsError(
                f"The endpoint did not answer within {TIMEOUT:.0f} seconds"
            ) from None
        except httpx.HTTPError as exc:
            raise MetricsError(f"Could not reach the endpoint ({type(exc).__name__})") from None


class ServiceTransport:
    """A Service inside the cluster, through the API server's proxy: the same credentials and
    the same route as every other read, so it also works through the KubeiQ Agent. The read-only
    role needs ``get`` on this one Service's ``services/proxy`` (docs/user/metrics.md)."""

    def __init__(self, api: ApiClient, config: MetricsConfig) -> None:
        self._api = api
        name = f"{config.scheme}:{config.service}:{config.port}"
        self._base = (
            f"/api/v1/namespaces/{config.namespace}/services/{name}/proxy{config.path_prefix}"
        )

    async def get(self, path: str, params: list[tuple[str, str]]) -> bytes:
        until = time.monotonic() + TIMEOUT  # for the whole answer, however slowly it comes

        def read() -> bytes:
            # Streamed, so an answer that is too large is dropped at the limit, not after it
            # was all in memory.
            raw = kube.open_stream(
                self._api, self._base + path, query=list(params), read_timeout=TIMEOUT
            )
            try:
                body = bytearray()
                for chunk in raw.stream(65536, decode_content=True):
                    body += chunk
                    if len(body) > MAX_BYTES:
                        raise MetricsError("The answer is too large. Narrow the query")
                    if time.monotonic() > until:  # this thread too stops, not only its caller
                        raise TimeoutError
                return bytes(body)
            finally:
                kube.abandon(raw)  # read to its end or not, it is not used again

        try:
            return await asyncio.wait_for(asyncio.to_thread(read), TIMEOUT + 5)
        except TimeoutError:
            raise MetricsError(f"The Service did not answer within {TIMEOUT:.0f} seconds") from None
        except ApiException as exc:
            if exc.status == 403:
                raise MetricsError(
                    "KubeiQ's role may not reach this Service. Add the rule shown in the docs"
                ) from None
            if exc.status == 404:
                raise MetricsError("The Service or its port was not found") from None
            if exc.status == 503:
                raise MetricsError("The Service has no pod that answers") from None
            if exc.body and exc.body.lstrip().startswith("{"):
                return str(exc.body).encode()  # Prometheus's own error, e.g. a bad query
            raise MetricsError(f"The cluster answered {exc.status}") from None
        except MetricsError:
            raise
        except Exception as exc:
            raise MetricsError(f"Could not reach the cluster ({type(exc).__name__})") from None


def now() -> datetime:
    return datetime.now(UTC)
