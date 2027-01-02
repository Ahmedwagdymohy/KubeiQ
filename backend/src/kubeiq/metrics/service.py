"""A cluster's metrics source: saved by an admin, found in the cluster, handed to callers."""

import asyncio
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import urlsplit

from kubernetes.client import ApiClient, CoreV1Api
from loguru import logger
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from kubeiq.clusters.registry import ClusterRegistry
from kubeiq.core.k8s import REQUEST_TIMEOUT
from kubeiq.db.models import DEFAULT_ORG, MetricsSourceRow
from kubeiq.metrics.client import MetricsSource, PromSource, ServiceTransport, UrlTransport
from kubeiq.metrics.models import MetricsConfig, MetricsError
from kubeiq.settings import crypto


class SavedSource(BaseModel):
    """What the API shows of a saved source. The secret is write-only (``secret_set``)."""

    config: MetricsConfig
    secret_set: bool = False
    updated_at: datetime | None = None
    updated_by: str | None = None


class Candidate(BaseModel):
    """A Service in the cluster that looks like a Prometheus-compatible API."""

    namespace: str
    service: str
    port: int
    product: str  # "Prometheus", "VictoriaMetrics", ...


# Well-known Services, most specific first: (name contains, port name or number, product, path).
_KNOWN: list[tuple[str, tuple[str | int, ...], str]] = [
    ("thanos-query", ("http", 9090, 10902), "Thanos"),
    ("mimir-query-frontend", ("http-metrics", 8080), "Mimir"),
    ("mimir-nginx", ("http", 80), "Mimir"),
    ("vmselect", ("http", 8481), "VictoriaMetrics"),
    ("vmsingle", ("http", 8429, 8428), "VictoriaMetrics"),
    ("victoria-metrics", ("http", 8428), "VictoriaMetrics"),
    ("prometheus-operated", ("web", "http-web", 9090), "Prometheus"),
    ("prometheus-k8s", ("web", 9090), "Prometheus"),
    ("prometheus-server", ("http", 80, 9090), "Prometheus"),
    ("kube-prometheus-stack-prometheus", ("http-web", "web", 9090), "Prometheus"),
    ("prometheus", ("web", "http-web", "http", 9090), "Prometheus"),
]
_NOT_AN_API: tuple[str, ...] = (
    "alertmanager",
    "node-exporter",
    "pushgateway",
    "operator",
    "kube-state-metrics",
    "adapter",
    "blackbox",
    "exporter",
    "grafana",
)


# Namespaces monitoring stacks install into by default.
_USUAL_NAMESPACES = frozenset(
    {
        "monitoring",
        "prometheus",
        "observability",
        "kube-prometheus-stack",
        "victoria-metrics",
        "mimir",
        "thanos",
        "cattle-monitoring-system",
        "openshift-monitoring",
        "gmp-system",
        "kube-system",
    }
)
_MAX_CANDIDATES = 50


async def _row(session: AsyncSession, cluster_id: str) -> MetricsSourceRow | None:
    return await session.get(MetricsSourceRow, (DEFAULT_ORG, cluster_id))


_SEALED = "enc:"  # a header value as it is stored: encrypted, like the token


def _config(row: MetricsSourceRow) -> MetricsConfig | None:
    """The saved source with its header values readable, for making requests."""
    try:
        saved = dict(row.config)
        saved["headers"] = {
            name: crypto.decrypt(value[len(_SEALED) :]) if value.startswith(_SEALED) else value
            for name, value in (saved.get("headers") or {}).items()
        }
        return MetricsConfig.model_validate(saved)
    except (ValueError, crypto.SecretError):
        logger.warning("The saved metrics source of {} cannot be read", row.cluster_id)
        return None


def same_place(one: MetricsConfig, other: MetricsConfig) -> bool:
    """Do both lead to the same server? A saved token or header is only ever sent there."""
    if one.mode != other.mode:
        return False
    if one.mode == "service":
        return (one.namespace, one.service, one.port, one.scheme) == (
            other.namespace,
            other.service,
            other.port,
            other.scheme,
        )
    a, b = urlsplit(one.url or ""), urlsplit(other.url or "")
    return (a.scheme, a.hostname, a.port) == (b.scheme, b.hostname, b.port)


class MovedError(ValueError):
    """The address changed, and what was saved for the old one was not entered again."""


async def with_saved(
    session: AsyncSession, cluster_id: str, config: MetricsConfig, secret: str | None
) -> tuple[MetricsConfig, str | None]:
    """The form's source with what it could not send filled in from the saved one: the token
    (``secret`` None) and header values left empty. Only for the same server: a saved secret
    never follows a new address (``MovedError``)."""
    row = await _row(session, cluster_id)
    saved = _config(row) if row else None
    wants_secret = secret is None and config.auth != "none"
    blank = [name for name, value in config.headers.items() if not value]
    if not wants_secret and not blank:
        return config, secret
    if row is None or saved is None:
        if blank:
            raise MovedError(f"Enter a value for the header {blank[0]}")
        if row is not None and wants_secret and row.secret:
            # What was saved cannot be read, so nobody knows which server the token was for:
            # it goes to none. Saving with the token typed again replaces it.
            raise MovedError("The saved source cannot be read. Enter the token again")
        return config, secret
    if not same_place(config, saved):
        if (wants_secret and row.secret) or blank:
            raise MovedError(
                "The address is not the saved one. Enter the token and header values again"
            )
        return config, secret
    if wants_secret and row.secret:
        secret = crypto.decrypt(row.secret)
    if blank:
        missing = [name for name in blank if name not in saved.headers]
        if missing:
            raise MovedError(f"Enter a value for the header {missing[0]}")
        headers = {n: v or saved.headers[n] for n, v in config.headers.items()}
        config = config.model_copy(update={"headers": headers})
    return config, secret


async def get(session: AsyncSession, cluster_id: str) -> SavedSource | None:
    row = await _row(session, cluster_id)
    config = _config(row) if row else None
    if row is None or config is None:
        return None
    return SavedSource(
        # Header values are write-only, like the token: the names come back, the values do not.
        config=config.model_copy(update={"headers": dict.fromkeys(config.headers, "")}),
        secret_set=bool(row.secret),
        updated_at=row.updated_at,
        updated_by=row.updated_by,
    )


async def save(
    session: AsyncSession, cluster_id: str, config: MetricsConfig, secret: str | None, by: str
) -> None:
    """``secret`` None keeps the saved one (the form never gets it back); "" clears it. A header
    with an empty value keeps its saved value. Neither is kept for another server
    (``MovedError``)."""
    config, _ = await with_saved(session, cluster_id, config, secret)
    row = await _row(session, cluster_id)
    if row is None:
        row = MetricsSourceRow(cluster_id=cluster_id, config={})
        session.add(row)
    if config.auth == "none":
        row.secret = None
    elif secret is not None:
        row.secret = crypto.encrypt(secret) if secret else None
    stored = config.model_dump(mode="json")
    stored["headers"] = {n: _SEALED + crypto.encrypt(v) for n, v in config.headers.items()}
    row.config = stored
    row.updated_at = datetime.now(UTC)
    row.updated_by = by
    await session.commit()


async def forget(session: AsyncSession, cluster_id: str) -> bool:
    row = await _row(session, cluster_id)
    if row is None:
        return False
    await session.delete(row)
    await session.commit()
    return True


def build(config: MetricsConfig, secret: str | None, api: ApiClient | None) -> MetricsSource:
    if config.mode == "url":
        return PromSource(UrlTransport(config, secret))
    if api is None:
        raise MetricsError("The cluster is not connected")
    return PromSource(ServiceTransport(api, config))


async def source_for(
    session: AsyncSession, registry: ClusterRegistry, cluster_id: str
) -> MetricsSource | None:
    """The cluster's metrics, ready to query, or None when it has no source (or it cannot be
    used). Never raises: metrics are extra evidence, and their absence must not end a scan."""
    row = await _row(session, cluster_id)
    config = _config(row) if row else None
    if row is None or config is None:
        return None
    try:
        secret = crypto.decrypt(row.secret) if row.secret else None
        api = registry.api_client(cluster_id) if config.mode == "service" else None
        return build(config, secret, api)
    except Exception as exc:
        logger.warning("Metrics of {} cannot be used: {}", cluster_id, type(exc).__name__)
        return None


async def test(source: MetricsSource) -> dict[str, Any]:
    """Ask for what every Prometheus has. Says what was found, for the form's Test button."""
    up = await source.instant("count(up)")
    targets = int(up.series[0].last or 0) if up.series else 0
    result: dict[str, Any] = {"ok": True, "targets": targets}
    # What the metric rules need. Their absence is not an error: charts still work.
    probes = {
        "containers": "count(container_cpu_usage_seconds_total)",
        "throttling": "count(container_cpu_cfs_periods_total)",
        "kube_state": "count(kube_pod_container_resource_limits)",
    }
    end = datetime.now(UTC)
    for name, query in probes.items():
        try:
            found = await source.instant(query, end)
            result[name] = bool(found.series and (found.series[0].last or 0) > 0)
        except MetricsError:
            result[name] = False
    return result


def _port(service: Any, wanted: tuple[str | int, ...]) -> int | None:
    ports = service.spec.ports or []
    for want in wanted:
        for port in ports:
            if want in (port.name, port.port):
                return int(port.port)
    return None


def _discover(api: ApiClient) -> list[Candidate]:
    services = CoreV1Api(api).list_service_for_all_namespaces(_request_timeout=REQUEST_TIMEOUT)
    found: list[Candidate] = []
    for service in services.items:
        if service.metadata is None or service.spec is None:
            continue
        name = service.metadata.name or ""
        if any(word in name for word in _NOT_AN_API):
            continue
        for part, ports, product in _KNOWN:
            if part in name and (port := _port(service, ports)):
                found.append(
                    Candidate(
                        namespace=service.metadata.namespace or "",
                        service=name,
                        port=port,
                        product=product,
                    )
                )
                break
    # Where monitoring is usually installed first, then the operator's own Service. A namespace's
    # name never pushes a candidate off the list: a look-alike in "a-team" must not hide the
    # real one in "monitoring".
    found.sort(
        key=lambda c: (
            c.namespace not in _USUAL_NAMESPACES,
            "operated" not in c.service,
            c.namespace,
            c.service,
        )
    )
    return found[:_MAX_CANDIDATES]


async def discover(api: ApiClient) -> list[Candidate]:
    return await asyncio.to_thread(_discover, api)


def window(minutes: int) -> tuple[datetime, datetime]:
    end = datetime.now(UTC)
    return end - timedelta(minutes=minutes), end
