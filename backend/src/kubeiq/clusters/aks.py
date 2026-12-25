"""Cluster source for Azure Kubernetes Service through the machine's managed identity (ADR 0027).

Azure Resource Manager lists the clusters of the subscriptions an admin chose, and every request
to a cluster carries a Microsoft Entra ID token for the AKS server application. A cluster without
Entra ID only has certificates of its local accounts, which KubeiQ never asks for.
"""

import base64
import re
import ssl
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import Any
from urllib.parse import quote

import yaml
from pydantic import BaseModel, Field, field_validator
from urllib3.exceptions import MaxRetryError, SSLError

from kubeiq.clusters import cloud_commands
from kubeiq.clusters.azure import AKS_SERVER, GUID, NO_VM_IDENTITY, Azure
from kubeiq.clusters.base import ClusterStatus, ConnectionMethod
from kubeiq.clusters.cloud import (
    MAX_CLUSTERS,
    Blocked,
    CloudCluster,
    CloudSource,
    Found,
    ScopeState,
    certificate,
    https_server,
    one_line,
)
from kubeiq.clusters.errors import CloudError

_API = "api-version=2024-09-01"
_RESOURCE = re.compile(
    r"/subscriptions/([0-9a-f-]{36})/resourcegroups/([\w().-]{1,90})"
    r"/providers/microsoft\.containerservice/managedclusters/([a-z0-9][a-z0-9_-]{0,62})",
    re.IGNORECASE,
)
# Azure records every read of a cluster's CA in its activity log, and a CA hardly ever changes.
_CA_AGE = timedelta(hours=6)

NO_ENTRA = (
    "It does not use Microsoft Entra ID, so a managed identity cannot sign in. Turn on Entra ID "
    "for the cluster, or connect it with the connect command"
)
LEGACY_ENTRA = (
    "It uses the retired Entra ID integration with its own applications. Move it to AKS-managed "
    "Entra ID, or connect it with the connect command"
)


class AksScope(BaseModel):
    subscription_id: str = Field(pattern=GUID)
    # Which managed identity to use, for a machine that has several.
    client_id: str | None = Field(default=None, pattern=GUID)

    @field_validator("subscription_id", "client_id", mode="before")
    @classmethod
    def _tidy(cls, value: object) -> object:
        return (value.strip().lower() or None) if isinstance(value, str) else value


class AksScopeStatus(AksScope, ScopeState):
    pass


class AksIdentity(BaseModel):
    principal_id: str | None = None
    client_id: str | None = None
    name: str | None = None
    subscription_id: str | None = None  # where KubeiQ runs, to start from
    error: str | None = None
    commands: list[str] = Field(default_factory=list)  # what gives this machine an identity


@dataclass(frozen=True)
class AksCluster(CloudCluster):
    resource_id: str = ""
    client_id: str | None = None
    azure_rbac: bool = False


class AksSource(CloudSource[AksScope, AksCluster]):
    method = ConnectionMethod.AKS
    cloud = "Azure"

    def __init__(self, azure: Azure | None = None) -> None:
        super().__init__()
        self._azure = azure or Azure()
        self._cas: dict[str, tuple[bytes, datetime]] = {}

    def key(self, scope: AksScope) -> str:
        return scope.subscription_id

    def identity(self) -> AksIdentity:
        """Which managed identity KubeiQ runs as. Blocking: it asks Azure."""
        try:
            principal = self._azure.principal()
        except CloudError as exc:
            vm = self._azure.vm()
            commands = []
            if vm and str(exc) == NO_VM_IDENTITY:
                commands = cloud_commands.assign_identity(
                    vm.name, vm.resource_group, vm.subscription_id, vm.scale_set
                )
            return AksIdentity(
                error=str(exc),
                commands=commands,
                subscription_id=vm.subscription_id if vm else None,
            )
        vm = self._azure.vm()
        return AksIdentity(
            principal_id=principal.id,
            client_id=principal.client_id,
            name=principal.name,
            subscription_id=vm.subscription_id if vm else None,
        )

    def grant(self, cluster: AksCluster, connect_url: str) -> list[str]:
        principal = self._azure.principal(cluster.client_id).id
        return cloud_commands.aks_read(
            cluster.resource_id, principal, cluster.azure_rbac, connect_url
        )

    def _find(self, scope: AksScope) -> Found[AksCluster]:
        items: list[Any] = []
        url: str | None = (
            f"/subscriptions/{scope.subscription_id}"
            f"/providers/Microsoft.ContainerService/managedClusters?{_API}"
        )
        for _ in range(MAX_CLUSTERS):  # a page can be empty and still have a next one
            if not url or len(items) >= MAX_CLUSTERS:
                break
            status, page = self._azure.arm("GET", url, scope.client_id)
            if status != 200:
                raise self._list_error(status, page, scope)
            items += page.get("value") or []
            url = page.get("nextLink")
        with ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(lambda item: self._parse(scope, item), items))
        return Found(
            [r for r in results if isinstance(r, AksCluster)],
            [r for r in results if isinstance(r, Blocked)],
        )

    def _parse(
        self, scope: AksScope, item: dict[str, Any]
    ) -> AksCluster | Blocked[AksCluster] | None:
        match = _RESOURCE.fullmatch(str(item.get("id")))
        if not match or match[1].lower() != scope.subscription_id:
            return None
        # Azure spells a resource group differently from call to call; the ID must not change.
        group, name = match[2], match[3]
        properties = item.get("properties") or {}
        entra = properties.get("aadProfile")
        access = properties.get("apiServerAccessProfile") or {}
        private = bool(access.get("enablePrivateCluster"))
        cluster = AksCluster(
            id=self.make_id(f"{scope.subscription_id}/{group.lower()}/{name}"),
            name=name,
            scope=self.key(scope),
            location=str(item.get("location") or ""),
            private=private,
            restricted=bool(access.get("authorizedIPRanges")),
            resource_id=(
                f"/subscriptions/{scope.subscription_id}/resourceGroups/{group}"
                f"/providers/Microsoft.ContainerService/managedClusters/{name}"
            ),
            client_id=scope.client_id,
            azure_rbac=bool(entra and entra.get("enableAzureRBAC")),
        )
        if not entra:
            return Blocked(cluster, NO_ENTRA)
        if not entra.get("managed") and entra.get("serverAppID"):
            return Blocked(cluster, LEGACY_ENTRA)
        if (properties.get("powerState") or {}).get("code") == "Stopped":
            return Blocked(cluster, "It is stopped")
        address = (properties.get("privateFQDN") if private else None) or properties.get("fqdn")
        if not address:
            return Blocked(cluster, "It is still being created")
        try:
            return replace(cluster, server=https_server(address), ca=self._ca(cluster))
        except NeedsAccessError as exc:
            return Blocked(cluster, str(exc), grant=True)
        except CloudError as exc:
            return Blocked(cluster, str(exc), passing=True)

    def _ca(self, cluster: AksCluster) -> bytes:
        """The cluster's CA. Azure only gives it inside a kubeconfig; for a cluster with Entra ID
        that file holds no credentials, and everything but the CA is dropped here at once."""
        known = self._cas.get(cluster.id)
        if known and self._azure.now() - known[1] < _CA_AGE:
            return known[0]
        path = quote(cluster.resource_id, safe="/")
        status, body = self._azure.arm(
            "POST", f"{path}/listClusterUserCredential?{_API}&format=exec", cluster.client_id
        )
        if status == 403:
            raise NeedsAccessError(
                "KubeiQ may not read the cluster's address and CA. It needs the role "
                f"{cloud_commands.AKS_CLUSTER_USER} on the cluster"
            )
        if status != 200:
            raise CloudError(_describe(status, body))
        try:
            config = yaml.safe_load(base64.b64decode(body["kubeconfigs"][0]["value"]))
            ca = certificate(config["clusters"][0]["cluster"]["certificate-authority-data"])
        except (KeyError, IndexError, TypeError, ValueError, yaml.YAMLError):
            raise CloudError("Azure returned no certificate authority for this cluster") from None
        self._cas[cluster.id] = (ca, self._azure.now())
        return ca

    def _list_error(self, status: int, body: dict[str, Any], scope: AksScope) -> CloudError:
        subscription = scope.subscription_id
        code = _code(body)
        if status == 403:
            principal = self._azure.principal(scope.client_id).id
            return CloudError(
                f"KubeiQ's identity {principal} may not list the clusters of subscription "
                f"{subscription}. A new role can take a few minutes to work",
                cloud_commands.aks_list(subscription, principal),
            )
        if code == "InvalidAuthenticationTokenTenant":
            return CloudError(
                f"Subscription {subscription} belongs to another Microsoft Entra tenant than this "
                "machine's identity"
            )
        if status == 404 or code in ("SubscriptionNotFound", "InvalidSubscriptionId"):
            return CloudError(f"Subscription {subscription} was not found")
        return CloudError(_describe(status, body))

    def _token(self, cluster: AksCluster) -> str:
        return self._azure.token(AKS_SERVER, cluster.client_id)

    def _no_access(self, cluster: AksCluster) -> str:
        missing = (
            f"the role {cloud_commands.AKS_READER} is missing"
            if cluster.azure_rbac
            else "KubeiQ's read-only role is not bound to it"
        )
        return (
            f"The cluster does not let KubeiQ's managed identity read it: {missing}. Fix, in "
            "Settings under Clusters, shows the commands"
        )

    def _private(self, cluster: AksCluster) -> str:
        return (
            "The cluster's API server is private and KubeiQ does not reach it. Run KubeiQ in the "
            "cluster's virtual network or one peered with it, where its private name resolves"
        )

    def explain_for(self, cluster: AksCluster, exc: Exception) -> ClusterStatus | None:
        reason = exc.reason if isinstance(exc, MaxRetryError) else exc
        if isinstance(reason, SSLError | ssl.SSLError):
            self._cas.pop(cluster.id, None)  # the CA may have been rotated: ask again next time
        return super().explain_for(cluster, exc)


class NeedsAccessError(CloudError):
    """Azure refused; the access commands fix it."""


def _code(body: dict[str, Any]) -> str:
    error = body.get("error")
    return str(error.get("code") or "") if isinstance(error, dict) else ""


def _describe(status: int, body: dict[str, Any]) -> str:
    if status == 429:
        return "Azure is limiting requests. KubeiQ tries again in a few minutes"
    code = one_line(_code(body), 60)
    return f"Azure Resource Manager error ({status}{f', {code}' if code else ''})"
