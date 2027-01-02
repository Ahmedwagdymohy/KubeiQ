"""The cluster KubeiQ itself runs in, read through the pod's own service account (ADR 0028).

Nothing is stored: Kubernetes mounts a short-lived token into the pod and renews it, and the client
reads it again every minute. What KubeiQ may do is decided by the roles bound to that account.
"""

import threading

from kubernetes import config as k8s_config
from kubernetes.client import ApiClient, Configuration

from kubeiq.clusters.base import ClusterInfo, ClusterNotFoundError, ClusterSource, ConnectionMethod


class InClusterSource(ClusterSource):
    method = ConnectionMethod.IN_CLUSTER

    def __init__(self, name: str | None = None) -> None:
        """``name`` is what the cluster is called in KubeiQ. None: KubeiQ does not run in a cluster,
        or should not read the one it runs in."""
        self._name = name
        # Not made from the name, so renaming the cluster keeps its projects and history.
        self.cluster_id = self.make_id("self")
        self._lock = threading.Lock()
        self._client: ApiClient | None = None

    def list_clusters(self) -> list[ClusterInfo]:
        if not self._name:
            return []
        return [
            ClusterInfo(
                id=self.cluster_id,
                name=self._name,
                method=self.method,
                server="https://kubernetes.default.svc",
                is_default=True,
            )
        ]

    def api_client(self, cluster_id: str) -> ApiClient:
        if not self._name or cluster_id != self.cluster_id:
            raise ClusterNotFoundError(cluster_id)
        with self._lock:
            if self._client is None:
                configuration = Configuration()
                k8s_config.load_incluster_config(client_configuration=configuration)
                self._client = ApiClient(configuration)
            return self._client
