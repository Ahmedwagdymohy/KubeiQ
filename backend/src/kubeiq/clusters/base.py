"""Core types for cluster access (ADR 0003).

Everything that needs to talk to a cluster asks a ``ClusterSource`` for an ``ApiClient``.
How the connection is made (kubeconfig, bearer token, in-cluster agent) stays hidden here.
"""

from abc import ABC, abstractmethod
from enum import StrEnum
from typing import Any

from kubernetes.client import ApiClient
from pydantic import BaseModel


class ConnectionMethod(StrEnum):
    KUBECONFIG = "kubeconfig"
    UPLOAD = "upload"  # kubeconfig files added in Settings, stored encrypted
    GKE = "gke"  # Google Kubernetes Engine through the machine's Google identity (ADR 0011)
    EKS = "eks"  # Amazon EKS through the machine's IAM role (ADR 0027)
    AKS = "aks"  # Azure Kubernetes Service through the machine's managed identity (ADR 0027)
    TOKEN = "token"  # noqa: S105 - planned: ServiceAccount bearer token (Phase 4)
    IN_CLUSTER = "in-cluster"  # the cluster KubeiQ runs in, through its pod's service account
    AGENT = "agent"  # planned: outbound in-cluster agent (Phase 5)


class ClusterInfo(BaseModel):
    id: str
    name: str
    method: ConnectionMethod
    server: str | None = None
    namespace: str | None = None
    is_default: bool = False
    # The CLI a context logs in with (gke-gcloud-auth-plugin, aws, az): not in KubeiQ's image.
    login: str | None = None
    hidden: bool = False  # an admin hid it (server kubeconfig contexts cannot be removed)


class ClusterStatus(BaseModel):
    reachable: bool
    version: str | None = None
    error: str | None = None
    # Reachable, but KubeiQ's identity may not read it (no RBAC binding): investigations would fail.
    can_read: bool | None = None


def exec_login(config: dict[str, Any], context: str) -> str | None:
    """The command a kubeconfig context logs in with, if it runs one (an exec plugin)."""
    spec = next(
        (c.get("context") or {} for c in config.get("contexts") or [] if c.get("name") == context),
        {},
    )
    user = next(
        (
            u.get("user") or {}
            for u in config.get("users") or []
            if u.get("name") == spec.get("user")
        ),
        {},
    )
    command = (user.get("exec") or {}).get("command")
    return str(command).rsplit("/", 1)[-1] if command else None


class ClusterNotFoundError(LookupError):
    def __init__(self, cluster_id: str) -> None:
        super().__init__(f"Cluster '{cluster_id}' not found")
        self.cluster_id = cluster_id


class ClusterSource(ABC):
    method: ConnectionMethod

    @abstractmethod
    def list_clusters(self) -> list[ClusterInfo]:
        """Return the clusters this source knows about. Must not contact the clusters."""

    @abstractmethod
    def api_client(self, cluster_id: str) -> ApiClient:
        """Return a client for the cluster. Raises ``ClusterNotFoundError`` if unknown."""

    def explain(self, cluster_id: str, exc: Exception) -> ClusterStatus | None:
        """What a failed probe means for this kind of connection; None: the usual description."""
        return None

    def make_id(self, name: str) -> str:
        return f"{self.method.value}:{name}"
