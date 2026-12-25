"""List the kinds beyond pods and workloads. Shared by Cluster Doctor and the Cluster Map.

Read-only, and it never lists Secrets. A kind that cannot be read (RBAC, API not served)
becomes a ``Gap``; the caller carries on with what it has.
"""

from concurrent.futures import ThreadPoolExecutor
from typing import Any

from kubernetes.client import (
    AdmissionregistrationV1Api,
    ApiClient,
    AppsV1Api,
    AutoscalingV2Api,
    BatchV1Api,
    CoreV1Api,
    CustomObjectsApi,
    NetworkingV1Api,
    PolicyV1Api,
    StorageV1Api,
)
from kubernetes.client.exceptions import ApiException

from kubeiq.collectors.models import Gap, Scope
from kubeiq.core.k8s import REQUEST_TIMEOUT

# name -> (API class, method for one namespace, method for all namespaces or the cluster)
_KINDS: dict[str, tuple[type, str | None, str]] = {
    "replicasets": (
        AppsV1Api,
        "list_namespaced_replica_set",
        "list_replica_set_for_all_namespaces",
    ),
    "jobs": (BatchV1Api, "list_namespaced_job", "list_job_for_all_namespaces"),
    "cronjobs": (BatchV1Api, "list_namespaced_cron_job", "list_cron_job_for_all_namespaces"),
    "persistentvolumeclaims": (
        CoreV1Api,
        "list_namespaced_persistent_volume_claim",
        "list_persistent_volume_claim_for_all_namespaces",
    ),
    "ingresses": (
        NetworkingV1Api,
        "list_namespaced_ingress",
        "list_ingress_for_all_namespaces",
    ),
    "horizontalpodautoscalers": (
        AutoscalingV2Api,
        "list_namespaced_horizontal_pod_autoscaler",
        "list_horizontal_pod_autoscaler_for_all_namespaces",
    ),
    "configmaps": (
        CoreV1Api,
        "list_namespaced_config_map",
        "list_config_map_for_all_namespaces",
    ),
    "services": (CoreV1Api, "list_namespaced_service", "list_service_for_all_namespaces"),
    "networkpolicies": (
        NetworkingV1Api,
        "list_namespaced_network_policy",
        "list_network_policy_for_all_namespaces",
    ),
    "poddisruptionbudgets": (
        PolicyV1Api,
        "list_namespaced_pod_disruption_budget",
        "list_pod_disruption_budget_for_all_namespaces",
    ),
    # Cluster-wide kinds: the same list whatever the namespace in scope.
    "storageclasses": (StorageV1Api, None, "list_storage_class"),
    "validatingwebhookconfigurations": (
        AdmissionregistrationV1Api,
        None,
        "list_validating_webhook_configuration",
    ),
    "mutatingwebhookconfigurations": (
        AdmissionregistrationV1Api,
        None,
        "list_mutating_webhook_configuration",
    ),
}


Timeout = tuple[float, float]
_AT_ONCE = 4  # lists in flight per call


def _gap(name: str, exc: Exception) -> Gap:
    return Gap(collector=name, error=str(exc).splitlines()[0][:200])


def list_kinds(
    api: ApiClient,
    scope: Scope,
    names: list[str],
    limit: int | None = None,
    timeout: Timeout = REQUEST_TIMEOUT,
) -> tuple[dict[str, list[Any]], list[Gap]]:
    """Objects per kind name, plus a gap for every kind that could not be read, or not whole
    when a ``limit`` is given."""

    def read(name: str) -> tuple[list[Any], Gap | None]:
        cls, namespaced, everywhere = _KINDS[name]
        client = cls(api)
        kw: dict[str, Any] = {"_request_timeout": timeout}
        if limit:
            kw["limit"] = limit
        try:
            if scope.namespace and namespaced:
                result = getattr(client, namespaced)(scope.namespace, **kw)
            else:
                result = getattr(client, everywhere)(**kw)
        except Exception as exc:  # RBAC or API not served
            return [], _gap(name, exc)
        more = limit and result.metadata and result.metadata._continue
        gap = Gap(collector=name, error=f"Only the first {limit} were read") if more else None
        return list(result.items), gap

    with ThreadPoolExecutor(max_workers=_AT_ONCE) as pool:
        results = dict(zip(names, pool.map(read, names), strict=True))
    return (
        {name: items for name, (items, _) in results.items()},
        [gap for _, gap in results.values() if gap],
    )


_GATEWAY_API = ("gateways", "httproutes", "grpcroutes")


def list_gateway_api(
    api: ApiClient,
    scope: Scope,
    names: tuple[str, ...] = _GATEWAY_API,
    limit: int | None = None,
    timeout: Timeout = REQUEST_TIMEOUT,
) -> tuple[dict[str, list[dict[str, Any]]], list[Gap]]:
    """Gateways and routes. A cluster without the Gateway API simply has none: no gap.

    Credentials without the permission get "forbidden" also when the API is not installed. When one
    of its kinds is not served the rest are taken as absent, not as unreadable.
    """

    absent: list[str] = []

    def read(name: str) -> tuple[list[dict[str, Any]], Gap | None]:
        custom = CustomObjectsApi(api)
        at = ("gateway.networking.k8s.io", "v1")
        kw: dict[str, Any] = {"_request_timeout": timeout}
        if limit:
            kw["limit"] = limit
        result: Any
        try:
            if scope.namespace:
                result = custom.list_namespaced_custom_object(*at, scope.namespace, name, **kw)
            else:
                result = custom.list_cluster_custom_object(*at, name, **kw)
        except ApiException as exc:
            if exc.status == 404:
                absent.append(name)
                return [], None
            return [], _gap(name, exc)
        except Exception as exc:
            return [], _gap(name, exc)
        more = limit and (result.get("metadata") or {}).get("continue")
        gap = Gap(collector=name, error=f"Only the first {limit} were read") if more else None
        return list(result.get("items") or []), gap

    with ThreadPoolExecutor(max_workers=len(names)) as pool:
        results = dict(zip(names, pool.map(read, names), strict=True))
    return (
        {name: items for name, (items, _) in results.items()},
        [] if absent else [gap for _, gap in results.values() if gap],
    )


def list_certificates(api: ApiClient, scope: Scope) -> list[dict[str, Any]]:
    """cert-manager Certificates, when the cluster has them. Their status holds the expiry
    date, so no Secret is read. Missing cert-manager (or no access) is not a gap."""
    custom = CustomObjectsApi(api)
    result: Any
    try:
        if scope.namespace:
            result = custom.list_namespaced_custom_object(
                "cert-manager.io",
                "v1",
                scope.namespace,
                "certificates",
                _request_timeout=REQUEST_TIMEOUT,
            )
        else:
            result = custom.list_cluster_custom_object(
                "cert-manager.io", "v1", "certificates", _request_timeout=REQUEST_TIMEOUT
            )
    except Exception:
        return []
    return list(result.get("items") or [])
