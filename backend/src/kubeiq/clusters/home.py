"""KubeiQ's own home: the namespace and pod it runs in, when it runs in a cluster.

Its pod holds the master key and the key that decrypts every saved credential. Nobody changes,
opens a terminal in or browses the files of that namespace through KubeiQ, whatever their role:
whoever could would become an admin of everything KubeiQ is connected to. That work is done
with kubectl, by someone the cluster itself trusts.

One step further out: a pod that reaches the node (``hostPath``, ``hostPID``, ``privileged``,
...) can read that namespace's Secrets from the node's disk, whatever namespace it is in. So on
the cluster KubeiQ runs in, YAML applied through KubeiQ may not ask for any of that
(``host_reach``) unless ``KUBEIQ_ALLOW_HOST_PODS_ON_HOME_CLUSTER`` is on. The rule covers what
KubeiQ applies. A namespace that does not enforce the ``baseline`` Pod Security level still
lets a controller (an operator's custom resource, a Helm hook) make such a pod.

The chart passes the namespace, pod name and pod UID in (fieldRef). Without them the service
account's mounted namespace and the hostname are used. Outside a cluster (Compose, a laptop) there
is no home and nothing is refused.
"""

import asyncio
import os
import time
from pathlib import Path
from typing import Any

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


async def runs_here(registry: ClusterRegistry, cluster_id: str) -> bool:
    """Is this the cluster KubeiQ's own pod is in? When it cannot be told, yes."""
    return await is_home(registry, cluster_id, namespace())


HOST_REFUSAL = (
    "KubeiQ runs in this cluster, and this asks for access to a node ({what}). A pod with it "
    "could read KubeiQ's keys, so it is not applied from KubeiQ. Use kubectl, or have the "
    "person who installed KubeiQ set KUBEIQ_ALLOW_HOST_PODS_ON_HOME_CLUSTER"
)
# Volumes that are the pod's own or the namespace's. Every other type (hostPath, nfs, csi, ...)
# reaches a node or something outside the cluster's own rules.
_VOLUMES = {
    "name", "configMap", "secret", "emptyDir", "persistentVolumeClaim", "projected",
    "downwardAPI", "ephemeral", "image",
}  # fmt: skip
_HOST_SWITCHES = ("hostPID", "hostIPC", "hostNetwork")
_ADDED_FREELY = {"NET_BIND_SERVICE"}


def _context_reach(context: Any) -> str | None:
    if not isinstance(context, dict):
        return None
    if context.get("privileged"):
        return "privileged"
    capabilities = context.get("capabilities")
    added = capabilities.get("add") if isinstance(capabilities, dict) else None
    if added and (not isinstance(added, list) or {str(a).upper() for a in added} - _ADDED_FREELY):
        return "added capabilities"
    for field in ("procMount", "sysctls", "seLinuxOptions"):
        if context.get(field) not in (None, "Default", [], {}):
            return field
    windows = context.get("windowsOptions")
    if isinstance(windows, dict) and windows.get("hostProcess"):
        return "hostProcess"
    for field in ("seccompProfile", "appArmorProfile"):
        profile = context.get(field)
        if isinstance(profile, dict) and profile.get("type") == "Unconfined":
            return f"{field} Unconfined"
    return None


def _pod_reach(spec: dict[str, Any]) -> str | None:
    for switch in _HOST_SWITCHES:
        if spec.get(switch):
            return switch
    if spec.get("nodeName"):
        return "nodeName"
    volumes = spec.get("volumes")
    for volume in volumes if isinstance(volumes, list) else []:
        other = set(volume) - _VOLUMES if isinstance(volume, dict) else {"volume"}
        if other:
            return f"a {sorted(other)[0]} volume"
    found = _context_reach(spec.get("securityContext"))
    if found:
        return found
    for group in ("containers", "initContainers", "ephemeralContainers"):
        containers = spec.get(group)
        for container in containers if isinstance(containers, list) else []:
            if not isinstance(container, dict):
                continue
            found = _context_reach(container.get("securityContext"))
            if found:
                return found
            ports = container.get("ports")
            for port in ports if isinstance(ports, list) else []:
                if isinstance(port, dict) and port.get("hostPort"):
                    return "hostPort"
    return None


def host_reach(obj: Any) -> str | None:
    """What in this object asks for access to a node, or None. Looks at every pod spec in it,
    wherever it is: a Pod, a workload's template, a CronJob's, a custom resource's. Also a
    PersistentVolume that is a directory of a node."""
    if isinstance(obj, list):
        return next((found for item in obj if (found := host_reach(item))), None)
    if not isinstance(obj, dict):
        return None
    if obj.get("kind") == "PersistentVolume" and isinstance(obj.get("spec"), dict):
        for kind in ("hostPath", "local"):
            if obj["spec"].get(kind):
                return f"a {kind} volume"
    if isinstance(obj.get("containers"), list):
        found = _pod_reach(obj)
        if found:
            return found
    return next((found for value in obj.values() if (found := host_reach(value))), None)


def names_home(target: str | None) -> bool:
    """Does a cluster-wide target name the home namespace itself (deleting or editing it)?"""
    home = namespace()
    if home is None or not target:
        return False
    kind, _, name = target.partition("/")
    return kind.lower() in ("namespace", "namespaces") and name == home


def forget() -> None:
    _known.clear()
