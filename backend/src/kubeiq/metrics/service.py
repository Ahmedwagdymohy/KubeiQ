"""A cluster's metrics source: saved by an admin, found in the cluster, handed to callers."""

import asyncio
from datetime import UTC, datetime, timedelta
from typing import Any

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


async def _row(session: AsyncSession, cluster_id: str) -> MetricsSourceRow | None:
    return await session.get(MetricsSourceRow, (DEFAULT_ORG, cluster_id))


def _config(row: MetricsSourceRow) -> MetricsConfig | None:
    try:
        return MetricsConfig.model_validate(row.config)
    except ValueError:
        logger.warning("The saved metrics source of {} cannot be read", row.cluster_id)
        return None


async def get(session: AsyncSession, cluster_id: str) -> SavedSource | None:
    row = await _row(session, cluster_id)
    config = _config(row) if row else None
    if row is None or config is None:
        return None
    return SavedSource(
        config=config,
        secret_set=bool(row.secret),
        updated_at=row.updated_at,
        updated_by=row.updated_by,
    )


async def save(
    session: AsyncSession, cluster_id: str, config: MetricsConfig, secret: str | None, by: str
) -> None:
    """``secret`` None keeps the saved one (the form never gets it back); "" clears it."""
    row = await _row(session, cluster_id)
    if row is None:
        row = MetricsSourceRow(cluster_id=cluster_id, config={})
        session.add(row)
    if config.auth == "none":
        row.secret = None
    elif secret is not None:
        row.secret = crypto.encrypt(secret) if secret else None
    row.config = config.model_dump(mode="json")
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


async def saved_secret(session: AsyncSession, cluster_id: str) -> str | None:
    """The saved token or password, for testing a form that did not type it again."""
    row = await _row(session, cluster_id)
    return crypto.decrypt(row.secret) if row and row.secret else None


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
    # One per namespace is enough to offer; the operator's own Service first.
    return sorted(found, key=lambda c: ("operated" not in c.service, c.namespace, c.service))[:8]


async def discover(api: ApiClient) -> list[Candidate]:
    return await asyncio.to_thread(_discover, api)


def window(minutes: int) -> tuple[datetime, datetime]:
    end = datetime.now(UTC)
    return end - timedelta(minutes=minutes), end
