"""Read what decides a workload's network protection. Lists only, no Secrets, page by page, and
each object reduced to the few fields that matter.

A kind the credentials may not read is reported as missing, never taken as "there are none".
"""

import re
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from kubernetes.client import ApiClient
from kubernetes.client.exceptions import ApiException
from loguru import logger
from pydantic import BaseModel, Field

from kubeiq.clusters.kube import resource_path
from kubeiq.core.k8s import get_json
from kubeiq.network.calico import CalicoPolicy
from kubeiq.network.istio import PeerAuthentication
from kubeiq.network.models import Enforcement
from kubeiq.network.policies import Policy

PAGE = 500
MAX_OBJECTS = 20_000
UPDATE_ROLE = "Update KubeiQ's read-only role to include it"

_WORKLOADS = {
    "Deployment": ("apps", "deployments"),
    "StatefulSet": ("apps", "statefulsets"),
    "DaemonSet": ("apps", "daemonsets"),
    "CronJob": ("batch", "cronjobs"),
    "Job": ("batch", "jobs"),
}
# DaemonSets of network plugins that apply network policies whenever they run.
_ENFORCERS = {
    "calico-node": "Calico",
    "canal": "Canal",
    "cilium": "Cilium",
    "anetd": "GKE Dataplane V2",
    "antrea-agent": "Antrea",
    "weave-net": "Weave Net",
    "azure-npm": "Azure Network Policy Manager",
    "ovnkube-node": "OVN-Kubernetes",
}
# Other kinds of policy. KubeiQ does not work out what they allow; it only has to know they exist.
_OTHER_POLICIES = {
    "ciliumnetworkpolicies": ("cilium.io", "Cilium network policies"),
    "ciliumclusterwidenetworkpolicies": ("cilium.io", "Cilium cluster-wide policies"),
    "adminnetworkpolicies": ("policy.networking.k8s.io", "admin network policies"),
    "baselineadminnetworkpolicies": ("policy.networking.k8s.io", "admin network policies"),
    "clusternetworkpolicies": ("policy.networking.k8s.io", "cluster network policies"),
}


class PodFacts(BaseModel):
    name: str
    namespace: str
    labels: dict[str, str] = Field(default_factory=dict)
    host_network: bool = False
    owned: bool = False
    mesh: bool | None = None  # its traffic goes through Istio; None: cannot be told


class WorkloadFacts(BaseModel):
    kind: str
    name: str
    namespace: str
    labels: dict[str, str] = Field(default_factory=dict)  # of the pods it makes
    selector: dict[str, str] = Field(default_factory=dict)
    host_network: bool = False


class NetworkState(BaseModel):
    workloads: list[WorkloadFacts] = Field(default_factory=list)
    pods: list[PodFacts] = Field(default_factory=list)
    namespaces: dict[str, dict[str, str]] = Field(default_factory=dict)  # labels
    policies: list[Policy] | None = None  # None: could not be read
    calico: list[CalicoPolicy] | None = Field(default_factory=list)
    calico_installed: bool = False
    # Namespaces (None: all) where another kind of policy exists, or may, and what it is.
    other: dict[str | None, str] = Field(default_factory=dict)
    peer_authentications: list[PeerAuthentication] | None = Field(default_factory=list)
    istio: bool = False
    istio_root: str | None = None
    enforcement: Enforcement = "unknown"
    plugin: str | None = None
    enforcement_note: str | None = None
    missing: list[str] = Field(default_factory=list)


class _Reader:
    def __init__(self, api: ApiClient, namespace: str | None) -> None:
        self.api = api
        self.namespace = namespace
        self.missing: list[str] = []
        self.blind = False  # the kinds this cluster serves could not be read
        self._groups: dict[str, str] | None = None
        self._resources: dict[str, set[str] | None] = {}

    def pages(self, path: str) -> Iterator[dict[str, Any]]:
        token, seen = "", 0
        while True:
            query = [("limit", str(PAGE)), *([("continue", token)] if token else [])]
            page = get_json(self.api, path, query)
            items = page.get("items") or []
            yield from items
            seen += len(items)
            token = (page.get("metadata") or {}).get("continue") or ""
            if not token:
                return
            if seen >= MAX_OBJECTS:
                raise _TooManyError(seen)

    def read[T](
        self,
        what: str,
        group: str,
        version: str,
        resource: str,
        convert: Callable[[dict[str, Any]], T | None],
        namespaced: bool = True,
        namespace: str | None = None,
    ) -> list[T] | None:
        """Every object of a kind, or None when the list is not complete."""
        within = (namespace or self.namespace) if namespaced else None
        found: list[T] = []
        try:
            for item in self.pages(resource_path(group, version, resource, within)):
                if (one := convert(item)) is not None:
                    found.append(one)
        except _TooManyError as exc:
            self.missing.append(f"This cluster has more than {exc.count:,} {what}")
            return None
        except Exception as exc:
            self.missing.append(_problem(what, exc))
            return None
        return found

    def version(self, group: str) -> str | None:
        """The version of a group the cluster prefers, or None when it is not served."""
        if self._groups is None:
            try:
                groups = get_json(self.api, "/apis").get("groups") or []
                self._groups = {
                    g["name"]: g["preferredVersion"]["version"]
                    for g in groups
                    if (g.get("preferredVersion") or {}).get("version")
                }
            except Exception as exc:
                self._groups = {}
                self.blind = True
                self.missing.append(_problem("the kinds this cluster serves", exc))
        return self._groups.get(group)

    def serves(self, group: str, resource: str) -> bool:
        version = self.version(group)
        if version is None:
            return False
        if group not in self._resources:
            try:
                found = get_json(self.api, f"/apis/{group}/{version}").get("resources") or []
                self._resources[group] = {r["name"] for r in found}
            except Exception:
                self._resources[group] = None  # the list itself will say what is wrong
        served = self._resources[group]
        return served is None or resource in served


class _TooManyError(Exception):
    def __init__(self, count: int) -> None:
        super().__init__(count)
        self.count = count


def _problem(what: str, exc: Exception) -> str:
    if isinstance(exc, ApiException) and exc.status in (401, 403):
        return f"KubeiQ may not read {what}. {UPDATE_ROLE}"
    logger.debug("Could not read {}: {}", what, exc)
    return f"KubeiQ could not read {what}"


def _template(kind: str, obj: dict[str, Any]) -> dict[str, Any]:
    spec = obj.get("spec") or {}
    if kind == "CronJob":
        spec = (spec.get("jobTemplate") or {}).get("spec") or {}
    return spec.get("template") or {}


def _workload(kind: str) -> Callable[[dict[str, Any]], WorkloadFacts | None]:
    def convert(obj: dict[str, Any]) -> WorkloadFacts | None:
        meta, status = obj["metadata"], obj.get("status") or {}
        if kind == "Job":
            finished = any(
                c.get("type") in ("Complete", "Failed") and c.get("status") == "True"
                for c in status.get("conditions") or []
            )
            if finished or any(o.get("controller") for o in meta.get("ownerReferences") or []):
                return None
        template = _template(kind, obj)
        selector = (obj.get("spec") or {}).get("selector") or {}
        return WorkloadFacts(
            kind=kind,
            name=meta["name"],
            namespace=meta["namespace"],
            labels=(template.get("metadata") or {}).get("labels") or {},
            selector=selector.get("matchLabels") or {},
            host_network=bool((template.get("spec") or {}).get("hostNetwork")),
        )

    return convert


def _pod(obj: dict[str, Any]) -> PodFacts | None:
    meta, spec = obj["metadata"], obj.get("spec") or {}
    if (obj.get("status") or {}).get("phase") in ("Succeeded", "Failed"):
        return None
    notes = meta.get("annotations") or {}
    containers = [*(spec.get("containers") or []), *(spec.get("initContainers") or [])]
    sidecar = any(c.get("name") == "istio-proxy" for c in containers)
    return PodFacts(
        name=meta["name"],
        namespace=meta["namespace"],
        labels=meta.get("labels") or {},
        host_network=bool(spec.get("hostNetwork")),
        owned=any(o.get("controller") for o in meta.get("ownerReferences") or []),
        mesh=sidecar or notes.get("ambient.istio.io/redirection") == "enabled",
    )


def _calico(obj: dict[str, Any]) -> CalicoPolicy:
    meta = obj["metadata"]
    return CalicoPolicy(
        name=meta["name"], namespace=meta.get("namespace"), spec=obj.get("spec") or {}
    )


def _read_calico(reader: _Reader, state: NetworkState) -> None:
    # The storage kinds first: Calico's own API server adds permissions of its own.
    for group in ("crd.projectcalico.org", "projectcalico.org"):
        if reader.serves(group, "globalnetworkpolicies"):
            break
    else:
        return
    version = reader.version(group) or "v1"
    state.calico_installed = True
    own = reader.read("Calico's network policies", group, version, "networkpolicies", _calico)
    shared = reader.read(
        "Calico's cluster-wide policies",
        group,
        version,
        "globalnetworkpolicies",
        _calico,
        namespaced=False,
    )
    state.calico = None if own is None or shared is None else own + shared


def _read_other_policies(reader: _Reader, state: NetworkState) -> None:
    for resource, (group, what) in _OTHER_POLICIES.items():
        if not reader.serves(group, resource):
            continue
        version = reader.version(group) or "v1"
        found = reader.read(
            what,
            group,
            version,
            resource,
            lambda o: (o["metadata"].get("namespace") or "",),
            namespaced=resource == "ciliumnetworkpolicies",
        )
        if found is None:
            state.other[None] = f"KubeiQ may not read this cluster's {what}"
        for (namespace,) in found or []:
            where = "this namespace" if namespace else "this cluster"
            state.other[namespace or None] = f"{where} has {what}, which KubeiQ does not evaluate"


_ROOT = re.compile(r"^rootNamespace:\s*[\"']?([a-z0-9-]+)[\"']?\s*$", re.MULTILINE)


def _read_istio(reader: _Reader, state: NetworkState) -> None:
    if not reader.serves("security.istio.io", "peerauthentications"):
        return
    state.istio = True
    version = reader.version("security.istio.io") or "v1"
    root = "istio-system"
    try:
        path = resource_path("", "v1", "configmaps", root, "istio")
        mesh = (get_json(reader.api, path).get("data") or {}).get("mesh") or ""
        found = _ROOT.search(mesh)
        state.istio_root = found.group(1) if found else root  # Istio's own default
    except Exception as exc:
        # Installed elsewhere, or not readable: the mesh's default is then not known.
        logger.debug("Could not read Istio's mesh settings: {}", exc)
    args = ("Istio's PeerAuthentications", "security.istio.io", version, "peerauthentications")
    policies = reader.read(*args, PeerAuthentication.parse)
    if policies is not None and reader.namespace and state.istio_root:
        if state.istio_root != reader.namespace:
            mesh_wide = reader.read(*args, PeerAuthentication.parse, namespace=state.istio_root)
            policies = None if mesh_wide is None else policies + mesh_wide
    state.peer_authentications = policies


class _Plugin(BaseModel):
    name: str
    ready: bool
    arguments: list[str]


def _plugin(obj: dict[str, Any]) -> _Plugin | None:
    name = obj["metadata"]["name"]
    if name not in {*_ENFORCERS, "aws-node", "kindnet"} and "flannel" not in name:
        return None
    containers = ((_template("DaemonSet", obj).get("spec") or {}).get("containers")) or []
    return _Plugin(
        name=name,
        ready=((obj.get("status") or {}).get("numberReady") or 0) > 0,
        arguments=[str(a) for c in containers for a in c.get("args") or []],
    )


def _read_plugin(reader: _Reader, state: NetworkState) -> None:
    """Does anything in this cluster apply network policies? Only said when it is certain."""
    everywhere = _Reader(reader.api, None)
    found = everywhere.read("the network plugin", "apps", "v1", "daemonsets", _plugin)
    if found is None:
        state.enforcement_note = "KubeiQ could not see which network plugin this cluster uses"
        return
    running = {p.name: p for p in found if p.ready}
    for name, label in _ENFORCERS.items():
        if name in running:
            state.enforcement, state.plugin = "enforced", label
            break
    else:
        if aws := running.get("aws-node"):
            state.plugin = "the Amazon VPC CNI"
            if "--enable-network-policy=true" in aws.arguments:
                state.enforcement = "enforced"
            elif "--enable-network-policy=false" in aws.arguments:
                state.enforcement = "not_enforced"
        elif any("flannel" in name for name in running):
            state.plugin, state.enforcement = "Flannel", "not_enforced"
        elif "kindnet" in running:
            state.plugin = "kindnet"
    if state.plugin == "Cilium" and _cilium_off(reader):
        state.enforcement = "not_enforced"
    if state.enforcement == "unknown":
        state.enforcement_note = (
            "KubeiQ cannot tell whether this cluster's network plugin applies network policies. "
            "Where it does not, they have no effect"
        )
    elif state.enforcement == "not_enforced":
        state.enforcement_note = (
            f"This cluster uses {state.plugin} without network policies: they have no effect here"
        )


def _cilium_off(reader: _Reader) -> bool:
    try:
        path = resource_path("", "v1", "configmaps", "kube-system", "cilium-config")
        return (get_json(reader.api, path).get("data") or {}).get("enable-policy") == "never"
    except Exception:
        return False


def _read_namespaces(reader: _Reader, state: NetworkState) -> None:
    def labels(obj: dict[str, Any]) -> tuple[str, dict[str, str]]:
        return obj["metadata"]["name"], obj["metadata"].get("labels") or {}

    if reader.namespace:
        try:
            path = resource_path("", "v1", "namespaces", None, reader.namespace)
            state.namespaces = dict([labels(get_json(reader.api, path))])
        except Exception as exc:
            reader.missing.append(_problem("the namespace", exc))
        return
    state.namespaces = dict(
        reader.read("namespaces", "", "v1", "namespaces", labels, namespaced=False) or []
    )


def collect(api: ApiClient, namespace: str | None = None) -> NetworkState:
    """One namespace, or the whole cluster."""
    if namespace:
        resource_path("", "v1", "pods", namespace)  # refuse a crooked name before any request
    state = NetworkState()
    reader = _Reader(api, namespace)
    reader.version("")  # discovery once, before the threads share it
    if reader.blind:
        state.other[None] = "KubeiQ could not see which kinds of policy this cluster has"

    def policies() -> None:
        state.policies = reader.read(
            "network policies", "networking.k8s.io", "v1", "networkpolicies", Policy.parse
        )

    def pods() -> None:
        state.pods = reader.read("pods", "", "v1", "pods", _pod) or []

    def workloads(kind: str) -> Callable[[], None]:
        group, resource = _WORKLOADS[kind]

        def run() -> None:
            found = reader.read(resource, group, "v1", resource, _workload(kind))
            state.workloads.extend(found or [])

        return run

    tasks: list[Callable[[], None]] = [
        policies,
        pods,
        *(workloads(kind) for kind in _WORKLOADS),
        lambda: _read_namespaces(reader, state),
        lambda: _read_calico(reader, state),
        lambda: _read_other_policies(reader, state),
        lambda: _read_istio(reader, state),
        lambda: _read_plugin(reader, state),
    ]
    with ThreadPoolExecutor(max_workers=4) as pool:
        for task in [pool.submit(t) for t in tasks]:
            task.result()
    state.missing = sorted(set(reader.missing))
    return state
