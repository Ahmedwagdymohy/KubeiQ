"""What an automatic fix would touch, checked on the live objects before anything is sent
(ADR 0070, point 9). Each answer is a sentence for the activity log; none means go on.

A person who applies the same fix sees a review and decides. Nobody looks here, so everything that
would need a judgement is a "no": the fix stays available in Cluster Doctor.
"""

from collections.abc import Callable
from typing import Any

from kubeiq.detectors.changes import (
    WORKLOADS,
    Change,
    SetIngressBackend,
    SetScaleTarget,
    SetSelector,
)
from kubeiq.fixes import live

MAX_REPLICAS = 20
MAX_PODS = 50  # of one finding, each read by name
SYSTEM_NAMESPACES = frozenset({"kube-system", "kube-public", "kube-node-lease", "kubeiq"})
# A reader of other objects in the fix's namespace: (kind, name or None, label selector) -> items.
# It returns None when the cluster would not say.
Reader = Callable[[str, str | None, dict[str, str] | None], list[dict[str, Any]] | None]


def _ready(pod: dict[str, Any]) -> bool:
    if (pod.get("metadata") or {}).get("deletionTimestamp"):
        return False
    conditions = (pod.get("status") or {}).get("conditions") or []
    return any(c.get("type") == "Ready" and c.get("status") == "True" for c in conditions)


def check(change: Change, obj: dict[str, Any], read: Reader) -> str | None:
    """Why KubeiQ will not make this change on its own, or None."""
    target = change.target
    if target.namespace in SYSTEM_NAMESPACES or target.namespace.startswith("kube-"):
        return f"{target.namespace} is a system namespace"
    if owners := live.managed_by(obj):
        tools = " and ".join(o.tool for o in owners)
        return f"{tools} manages this object, so the change belongs in its source"
    if target.kind in WORKLOADS:
        return _workload(target.kind, obj)
    if isinstance(change, SetSelector):
        return _selector(obj, read)
    if isinstance(change, SetIngressBackend):
        return _backend(change, read)
    if isinstance(change, SetScaleTarget):
        return _scale_target(change, obj, read)
    return "KubeiQ has no check for this kind of change"


def _uid(obj: dict[str, Any]) -> str:
    return str((obj.get("metadata") or {}).get("uid") or "")


def _controller(obj: dict[str, Any]) -> tuple[str, str, str]:
    """The kind, uid and name of the controller an object says it has."""
    for ref in (obj.get("metadata") or {}).get("ownerReferences") or []:
        if ref.get("controller"):
            return str(ref.get("kind") or ""), str(ref.get("uid") or ""), str(ref.get("name") or "")
    return "", "", ""


def owned(kind: str, obj: dict[str, Any], affected: list[str], read: Reader) -> str | None:
    """Why the pods of a finding are not proven to be this workload's, or None.

    The rules tie a pod to its workload by name and labels, which anyone who may create a pod can
    imitate. Before KubeiQ changes a workload on its own, every pod the finding came from must be
    owned by it, by uid: Pod -> ReplicaSet -> Deployment, or Pod -> StatefulSet.

    Each pod and each ReplicaSet is read by its name, never from a list of the namespace: a
    namespace with many old ReplicaSets is as easy to answer for as a small one."""
    target = _uid(obj)
    # A finding also names the workload itself (its stalled rollout): only its pods are checked.
    names = sorted({ref.rsplit("/", 1)[-1] for ref in affected if ref.startswith("Pod/")})
    if not target or not names:
        return "KubeiQ could not tie this problem to pods of the workload"
    if len(names) > MAX_PODS:
        return f"The problem shows on more than {MAX_PODS} pods, too many to check one by one"
    sets: dict[tuple[str, str], bool] = {}  # (name, uid) of a ReplicaSet -> it is this Deployment's
    for name in names:
        found = read("Pod", name, None)
        if found is None:
            return f"KubeiQ could not read pod {name}"
        owner, uid, owner_name = _controller(found[0]) if found else ("", "", "")
        if kind != "Deployment":
            mine = (owner, uid) == (kind, target)
        elif owner != "ReplicaSet" or not uid or not owner_name:
            mine = False
        else:
            if (owner_name, uid) not in sets:
                parent = read("ReplicaSet", owner_name, None)
                if parent is None:
                    return f"KubeiQ could not read ReplicaSet {owner_name}"
                sets[(owner_name, uid)] = bool(parent) and (
                    _uid(parent[0]) == uid and _controller(parent[0])[:2] == ("Deployment", target)
                )
            mine = sets[(owner_name, uid)]
        if not mine:
            gone = "" if found else " (it is gone)"
            return (
                f"Pod {name} shows the problem but is not owned by this {kind}{gone}, so the "
                "problem may not be the workload's"
            )
    return None


def _workload(kind: str, obj: dict[str, Any]) -> str | None:
    spec, status = obj.get("spec") or {}, obj.get("status") or {}
    if kind == "DaemonSet":
        return "It is a DaemonSet: a change replaces a pod on every node"
    if spec.get("paused"):
        return "The Deployment is paused, so a change would not roll out"
    update = spec.get("updateStrategy") or {}
    if update.get("type") == "OnDelete" or (update.get("rollingUpdate") or {}).get("partition"):
        return "Its update strategy does not replace every pod, so the result could not be checked"
    replicas = spec.get("replicas", 1)
    if not isinstance(replicas, int) or replicas == 0:
        return "It is scaled to zero, so the result could not be checked"
    if replicas > MAX_REPLICAS:
        return (
            f"It has {replicas} replicas, more than the {MAX_REPLICAS} an automatic fix may replace"
        )
    serving = status.get("availableReplicas") or 0
    if (spec.get("strategy") or {}).get("type") == "Recreate" and serving:
        return f"Its rollout stops every pod first (Recreate) and {serving} still serve"
    return None


def _selector(obj: dict[str, Any], read: Reader) -> str | None:
    selector = (obj.get("spec") or {}).get("selector") or {}
    if not selector:
        return "The Service has no selector"
    pods = read("Pod", None, {str(k): str(v) for k, v in selector.items()})
    if pods is None:
        return "KubeiQ could not see which pods the Service reaches now"
    if any(_ready(p) for p in pods):
        return "The Service still reaches ready pods, so changing its selector could move traffic"
    return None


def _backend(change: SetIngressBackend, read: Reader) -> str | None:
    old = read("Service", change.was, None)
    if old is None:
        return "KubeiQ could not see whether the Ingress's Service exists"
    if old:
        return f"Service {change.was} exists now, so the Ingress may be serving again"
    new = read("Service", change.value, None)
    if not new:
        return f"Service {change.value} could not be read"
    return None


def _scale_target(change: SetScaleTarget, obj: dict[str, Any], read: Reader) -> str | None:
    spec = obj.get("spec") or {}
    kind = str((spec.get("scaleTargetRef") or {}).get("kind") or "")
    if kind not in ("Deployment", "StatefulSet"):
        return "The autoscaler targets a kind KubeiQ does not resize on its own"
    found = read(kind, change.value, None)
    if not found:
        return f"{kind} {change.value} could not be read"
    replicas = (found[0].get("spec") or {}).get("replicas", 1)
    low, high = spec.get("minReplicas") or 1, spec.get("maxReplicas") or 0
    if not isinstance(replicas, int) or not low <= replicas <= high:
        return (
            f"{kind} {change.value} has {replicas} replicas, outside the autoscaler's {low} to "
            f"{high}: it would be resized at once"
        )
    others = read("HorizontalPodAutoscaler", None, None)
    if others is None:
        return "KubeiQ could not see the other autoscalers of the namespace"
    me = (obj.get("metadata") or {}).get("name")
    for other in others:
        ref = (other.get("spec") or {}).get("scaleTargetRef") or {}
        if (ref.get("kind"), ref.get("name")) == (kind, change.value) and (
            (other.get("metadata") or {}).get("name") != me
        ):
            return f"{kind} {change.value} already has an autoscaler"
    return None
