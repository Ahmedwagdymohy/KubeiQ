"""List the kinds beyond pods and workloads. Shared by Cluster Doctor and the Cluster Map.

Read-only, and it never lists Secrets. A kind that cannot be read (RBAC, API not served)
becomes a ``Gap``; the caller carries on with what it has.
"""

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
    StorageV1Api,
)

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


def list_kinds(
    api: ApiClient, scope: Scope, names: list[str]
) -> tuple[dict[str, list[Any]], list[Gap]]:
    """Objects per kind name, plus a gap for every kind that could not be read."""
    found: dict[str, list[Any]] = {}
    gaps: list[Gap] = []
    for name in names:
        cls, namespaced, everywhere = _KINDS[name]
        client = cls(api)
        try:
            if scope.namespace and namespaced:
                result = getattr(client, namespaced)(
                    scope.namespace, _request_timeout=REQUEST_TIMEOUT
                )
            else:
                result = getattr(client, everywhere)(_request_timeout=REQUEST_TIMEOUT)
        except Exception as exc:  # RBAC or API not served
            gaps.append(Gap(collector=name, error=str(exc).splitlines()[0][:200]))
            found[name] = []
            continue
        found[name] = list(result.items)
    return found, gaps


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
