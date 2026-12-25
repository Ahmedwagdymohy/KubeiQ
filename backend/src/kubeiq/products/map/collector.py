"""Kinds the map shows beyond the troubleshooting collectors. Read-only; never lists Secrets."""

from collections.abc import Callable
from typing import Any

from kubernetes.client import ApiClient

from kubeiq.collectors import listing
from kubeiq.collectors.models import Gap, Scope
from kubeiq.relations import resources as convert
from kubeiq.relations.models import Resource

# ConfigMaps every namespace gets; they only add noise to the map.
_SYSTEM_CONFIGMAPS = {"kube-root-ca.crt"}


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
    found, gaps = listing.list_kinds(api, scope, [*kinds, "configmaps"])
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
    configmaps = [
        f"{cm.metadata.namespace}/{cm.metadata.name}"
        for cm in found["configmaps"]
        if cm.metadata.name not in _SYSTEM_CONFIGMAPS
    ]
    return resources, configmaps, gaps
