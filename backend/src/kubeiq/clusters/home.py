"""KubeiQ's own home: the namespace and pod it runs in, when it runs in a cluster.

Its pod holds the master key and the key that decrypts every saved credential. Nobody changes,
opens a terminal in or browses the files of that namespace through KubeiQ, whatever their role:
whoever could would become an admin of everything KubeiQ is connected to. That work is done
with kubectl, by someone the cluster itself trusts.

The chart passes the namespace, pod name and pod UID in (fieldRef). Without them the service
account's mounted namespace and the hostname are used. Outside a cluster (Compose, a laptop) there
is no home and nothing is refused.
"""

import asyncio
import os
import time
from pathlib import Path

from kubernetes.client import ApiClient
from kubernetes.client.exceptions import ApiException

from kubeiq.clusters import kube
from kubeiq.clusters.base import ConnectionMethod
from kubeiq.clusters.kube import resource_path
from kubeiq.clusters.registry import ClusterRegistry

_MOUNTED = Path("/var/run/secrets/kubernetes.io/serviceaccount/namespace")
_REMEMBER = 300.0  # seconds a cluster's answer to "is this where I run?" is kept
_known: dict[str, tuple[float, bool]] = {}

REFUSAL = (
    "This is the namespace KubeiQ itself runs in. It holds KubeiQ's keys, so it cannot be "
    "changed or opened from KubeiQ. Use kubectl"
)


def namespace() -> str | None:
    """The namespace KubeiQ's pod is in. None when KubeiQ does not run in a cluster."""
    named = os.environ.get("KUBEIQ_POD_NAMESPACE", "").strip()
    if named:
        return named
    try:
        return _MOUNTED.read_text().strip() or None
    except OSError:
        return None


def _pod() -> tuple[str, str]:
    name = os.environ.get("KUBEIQ_POD_NAME", "").strip() or os.environ.get("HOSTNAME", "").strip()
    return name, os.environ.get("KUBEIQ_POD_UID", "").strip()


def _lives_in(api: ApiClient, home: str) -> bool:
    """Is this cluster the one KubeiQ's pod is in? Asked through a connection that is not the
    pod's own (an uploaded kubeconfig or an agent pointing at the same cluster)."""
    name, uid = _pod()
    if not name:
        return True  # cannot tell: a namespace with KubeiQ's name is treated as its home
    try:
        pod = kube.request(api, "GET", resource_path("", "v1", "pods", home, name))
    except ApiException as exc:
        return bool(exc.status != 404)  # no such pod there: another cluster. Anything else: unknown
    except Exception:
        return True
    found = str(((pod or {}).get("metadata") or {}).get("uid") or "")
    return not uid or not found or uid == found


async def is_home(registry: ClusterRegistry, cluster_id: str, where: str | None) -> bool:
    """Is ``where`` on this cluster the namespace KubeiQ runs in? When it cannot be told, yes."""
    home = namespace()
    if home is None or where != home:
        return False
    if cluster_id.startswith(f"{ConnectionMethod.IN_CLUSTER.value}:"):
        return True
    kept = _known.get(cluster_id)
    if kept and time.monotonic() - kept[0] < _REMEMBER:
        return kept[1]
    try:
        api = registry.api_client(cluster_id)
        answer = await asyncio.wait_for(asyncio.to_thread(_lives_in, api, home), 15)
    except Exception:
        return True
    _known[cluster_id] = (time.monotonic(), answer)
    return answer


def names_home(target: str | None) -> bool:
    """Does a cluster-wide target name the home namespace itself (deleting or editing it)?"""
    home = namespace()
    if home is None or not target:
        return False
    kind, _, name = target.partition("/")
    return kind.lower() in ("namespace", "namespaces") and name == home


def forget() -> None:
    _known.clear()
