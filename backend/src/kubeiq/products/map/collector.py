"""Kinds the map shows beyond the troubleshooting collectors. Read-only; never lists Secrets."""

from collections.abc import Callable
from typing import Any

from kubernetes.client import ApiClient

from kubeiq.clusters.kube import METADATA_LIST, request, resource_path
from kubeiq.collectors import listing
from kubeiq.collectors.models import Gap, Scope
from kubeiq.relations import resources as convert
from kubeiq.relations.models import Resource

# ConfigMaps every namespace gets; they only add noise to the map.
_SYSTEM_CONFIGMAPS = {"kube-root-ca.crt"}


def _configmaps(api: ApiClient, scope: Scope) -> tuple[list[str], list[Gap]]:
    """Every ConfigMap as "namespace/name". Only metadata is asked for: values are not needed, and
    a Helm release kept in a ConfigMap holds the chart's (ADR 0034)."""
    path = resource_path("", "v1", "configmaps", scope.namespace)
    try:
        body = request(api, "GET", path, accept=METADATA_LIST)
    except Exception as exc:  # RBAC, or an API server that did not answer
        error = (str(exc) or type(exc).__name__).splitlines()[0][:200]
        return [], [Gap(collector="configmaps", error=error)]
    names = [item["metadata"] for item in body.get("items") or []]
    return [
        f"{m['namespace']}/{m['name']}" for m in names if m["name"] not in _SYSTEM_CONFIGMAPS
    ], []


def collect(api: ApiClient, scope: Scope) -> tuple[list[Resource], list[str], list[Gap]]:
    """Returns (resources, configmap names, gaps). A failing kind becomes a gap."""
    kinds: dict[str, Callable[[Any], Resource | None]] = {
        "replicasets": convert.replica_set,
        "jobs": convert.job,
        "cronjobs": convert.cron_job,
        "persistentvolumeclaims": convert.pvc,
        "ingresses": convert.ingress,
        "horizontalpodautoscalers": convert.hpa,
        "networkpolicies": convert.network_policy,
    }
    found, gaps = listing.list_kinds(api, scope, list(kinds))
    configmaps, configmap_gaps = _configmaps(api, scope)
    gaps += configmap_gaps
    # Gateway API kinds are custom resources: most clusters lack them, and that is not a gap.
    gateway, gateway_gaps = listing.list_gateway_api(api, scope)
    gaps += gateway_gaps
    found |= gateway
    kinds |= {name: convert.GATEWAY_API[name] for name in gateway}
    resources = [
        resource
        for name, to_resource in kinds.items()
        for item in found[name]
        if (resource := to_resource(item))
    ]
    return resources, configmaps, gaps
