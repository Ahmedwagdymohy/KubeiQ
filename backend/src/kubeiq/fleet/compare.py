"""How the same namespace, or the same workload, differs between two clusters.

Only what someone set takes part: images, replicas, resources, environment, probes, ConfigMap
keys, Service ports, Ingress hosts, autoscaler bounds. Status, managedFields, uids, timestamps
and annotations that tools write never do. A Secret is compared by its name alone: KubeiQ does
not read what is in it. A value that may be secret is compared by fingerprint and not shown.
"""

from concurrent.futures import Future, ThreadPoolExecutor
from typing import Any, Literal, NamedTuple, NoReturn

from kubernetes.client import ApiClient
from kubernetes.client.exceptions import ApiException
from pydantic import BaseModel, Field

from kubeiq.changes import spec
from kubeiq.changes.cluster import config_values
from kubeiq.clusters.errors import describe_error
from kubeiq.clusters.kube import (
    HELM_RECORD,
    METADATA_LIST,
    METADATA_ONLY,
    hides_values,
    request,
    resource_path,
)
from kubeiq.core.k8s import REQUEST_TIMEOUT
from kubeiq.security.redaction import redact_env_value

LIST_LIMIT = 500  # objects of one kind in a namespace; more is said, not hidden
MAX_DIFFERENCES = 60  # per object
MAX_VALUE = 120
MAX_REFERENCES = 40

State = Literal["same", "different", "only_left", "only_right"]


class Kind(NamedTuple):
    group: str
    version: str
    resource: str
    kind: str
    plural: str
    workload: bool = False


WORKLOAD_KINDS = [
    Kind("apps", "v1", "deployments", "Deployment", "Deployments", True),
    Kind("apps", "v1", "statefulsets", "StatefulSet", "StatefulSets", True),
    Kind("apps", "v1", "daemonsets", "DaemonSet", "DaemonSets", True),
    Kind("batch", "v1", "cronjobs", "CronJob", "CronJobs", True),
]
CONFIGMAP = Kind("", "v1", "configmaps", "ConfigMap", "ConfigMaps")
SECRET = Kind("", "v1", "secrets", "Secret", "Secrets")
KINDS = [
    *WORKLOAD_KINDS,
    CONFIGMAP,
    SECRET,
    Kind("", "v1", "services", "Service", "Services"),
    Kind("networking.k8s.io", "v1", "ingresses", "Ingress", "Ingresses"),
    Kind("autoscaling", "v2", "horizontalpodautoscalers", "HorizontalPodAutoscaler", "Autoscalers"),
]

# Written by controllers and tools, not by whoever configured the object.
_NOISE_LABELS = {
    "pod-template-hash",
    "controller-revision-hash",
    "controller-uid",
    "batch.kubernetes.io/controller-uid",
    "statefulset.kubernetes.io/pod-name",
}
_NOISE_ANNOTATIONS = ("kubectl.kubernetes.io/", "deployment.kubernetes.io/", "meta.helm.sh/")
# In every namespace, the same everywhere or different by design.
_SKIPPED_CONFIGMAPS = {"kube-root-ca.crt"}
_NOT_HELM = "owner!=helm"  # Helm's release records carry this label; they are never read


class Difference(BaseModel):
    area: str  # "image", "replicas", "env", "config", "resources", "labels", ...
    what: str  # "Image of app", "Key LOG_LEVEL"
    left: str | None = None
    right: str | None = None
    only: Literal["left", "right"] | None = None  # set on one side and not on the other
    hidden: bool = False  # differs, and the values may hold a secret


class ObjectDiff(BaseModel):
    kind: str
    name: str
    state: State
    differences: list[Difference] = Field(default_factory=list)
    more: int = 0  # differences left out of the list


class Side(BaseModel):
    cluster_id: str
    cluster_name: str
    namespace: str


class Comparison(BaseModel):
    left: Side
    right: Side
    objects: list[ObjectDiff]  # what differs first, then what is on one side only, then the same
    same: int = 0
    different: int = 0
    only_left: int = 0
    only_right: int = 0
    notes: list[str] = Field(default_factory=list)  # what could not be compared, and why


class CompareError(Exception):
    """One of the two clusters could not be read."""


Objects = dict[tuple[str, str], dict[str, Any]]  # (kind, name) -> the object


class Loaded(NamedTuple):
    objects: Objects
    unread: dict[str, str]  # kind -> why it could not be read
    cut: set[str]  # kinds with more objects than were read


def _get(api: ApiClient, path: str, **more: Any) -> Any:
    return request(api, "GET", path, timeout=REQUEST_TIMEOUT, **more)


def _list(api: ApiClient, kind: Kind, namespace: str) -> tuple[list[dict[str, Any]], bool]:
    """A kind's objects in the namespace. Secrets as metadata only; ConfigMaps without Helm's
    release records, whose payload is treated like a Secret's (ADR 0034)."""
    path = resource_path(kind.group, kind.version, kind.resource, namespace)
    query: list[tuple[str, Any]] = [("limit", LIST_LIMIT)]
    if kind is CONFIGMAP:
        query.append(("labelSelector", _NOT_HELM))
    accept = METADATA_LIST if kind is SECRET else "application/json"
    body = _get(api, path, query=query, accept=accept)
    items = [
        item
        for item in body.get("items") or []
        if (name := (item.get("metadata") or {}).get("name")) and not _left_out(kind, name)
    ]
    return items, bool((body.get("metadata") or {}).get("continue"))


def _left_out(kind: Kind, name: str) -> bool:
    if kind is CONFIGMAP:
        return name in _SKIPPED_CONFIGMAPS or hides_values("", "configmaps", name)
    # Helm's records are named after the release's revision: they differ by design.
    return kind is SECRET and name.startswith(HELM_RECORD)


def _run[T](calls: dict[T, Any]) -> dict[T, Future[Any]]:
    """Run these at once and wait for all. Each is one request with its own time limit."""
    with ThreadPoolExecutor(max_workers=8) as pool:
        return {key: pool.submit(call) for key, call in calls.items()}


def _refused(exc: BaseException) -> bool:
    return isinstance(exc, ApiException) and exc.status in (403, 404)


def _reraise(exc: BaseException) -> NoReturn:
    raise CompareError(describe_error(exc) if isinstance(exc, Exception) else str(exc)) from exc


def load_namespace(api: ApiClient, namespace: str) -> Loaded:
    futures = _run({kind: (lambda k=kind: _list(api, k, namespace)) for kind in KINDS})
    loaded = Loaded({}, {}, set())
    failed = [exc for f in futures.values() if (exc := f.exception()) and not _refused(exc)]
    if len(failed) == len(futures):
        _reraise(failed[0])  # the cluster does not answer at all
    for kind, future in futures.items():
        if exc := future.exception():
            # A kind this cluster does not serve, KubeiQ may not list, or that did not answer
            # in time is said, and left out. It is never reported as missing.
            loaded.unread[kind.kind] = describe_error(exc) if isinstance(exc, Exception) else ""
            continue
        items, more = future.result()
        if more:
            loaded.cut.add(kind.kind)
        for item in items:
            loaded.objects[(kind.kind, item["metadata"]["name"])] = item
    return loaded


def _one(api: ApiClient, kind: Kind, namespace: str, name: str) -> dict[str, Any] | None:
    """An object by name, or None when it is not there."""
    secret = kind is SECRET or hides_values(kind.group, kind.resource, name)
    path = resource_path(kind.group, kind.version, kind.resource, namespace, name)
    try:
        found: dict[str, Any] = _get(
            api, path, accept=METADATA_ONLY if secret else "application/json"
        )
    except ApiException as exc:
        if exc.status == 404:
            return None
        raise
    return found


def template_of(kind: str, obj: dict[str, Any]) -> dict[str, Any]:
    body = obj.get("spec") or {}
    if kind == "CronJob":
        body = (body.get("jobTemplate") or {}).get("spec") or {}
    template: dict[str, Any] = body.get("template") or {}
    return template


def secret_names(pod_spec: dict[str, Any]) -> set[str]:
    """Secrets a pod reads: mounted, in its environment, or to pull its images."""
    found: set[str | None] = set()
    for volume in pod_spec.get("volumes") or []:
        found.add((volume.get("secret") or {}).get("secretName"))
        for source in (volume.get("projected") or {}).get("sources") or []:
            found.add((source.get("secret") or {}).get("name"))
    for ref in pod_spec.get("imagePullSecrets") or []:
        found.add(ref.get("name"))
    for container in [*(pod_spec.get("initContainers") or []), *(pod_spec.get("containers") or [])]:
        for source in container.get("envFrom") or []:
            found.add((source.get("secretRef") or {}).get("name"))
        for env in container.get("env") or []:
            found.add(((env.get("valueFrom") or {}).get("secretKeyRef") or {}).get("name"))
    return {name for name in found if name}


def workload_kind(name: str) -> Kind:
    wanted = name.strip().lower()
    for kind in WORKLOAD_KINDS:
        if wanted in (kind.kind.lower(), kind.resource):
            return kind
    raise ValueError(f"{name!r} is not a workload kind that can be compared")


def load_workload(
    api: ApiClient, kind: Kind, namespace: str, name: str
) -> tuple[Loaded, set[str], set[str]]:
    """The workload, and the names of the ConfigMaps and Secrets its pods read."""
    loaded = Loaded({}, {}, set())
    try:
        workload = _one(api, kind, namespace, name)
    except ApiException as exc:
        if exc.status != 403:
            _reraise(exc)
        loaded.unread[kind.kind] = describe_error(exc)
        workload = None
    except Exception as exc:
        _reraise(exc)
    if workload is None:
        return loaded, set(), set()
    loaded.objects[(kind.kind, name)] = workload
    pod_spec = template_of(kind.kind, workload).get("spec") or {}
    return loaded, set(spec.config_names(pod_spec)), secret_names(pod_spec)


def load_references(
    api: ApiClient, namespace: str, loaded: Loaded, configmaps: set[str], secrets: set[str]
) -> None:
    """Add the ConfigMaps and Secrets with these names, where they exist."""
    wanted = [(CONFIGMAP, n) for n in sorted(configmaps) if not hides_values("", "configmaps", n)]
    wanted += [(SECRET, n) for n in sorted(secrets)]
    if len(wanted) > MAX_REFERENCES:
        loaded.cut.add(CONFIGMAP.kind)
        wanted = wanted[:MAX_REFERENCES]
    futures = _run({(k, n): (lambda k=k, n=n: _one(api, k, namespace, n)) for k, n in wanted})
    for (kind, name), future in futures.items():
        if exc := future.exception():
            loaded.unread[kind.kind] = describe_error(exc) if isinstance(exc, Exception) else ""
        elif (found := future.result()) is not None:
            loaded.objects[(kind.kind, name)] = found


def _shown(key: str, value: Any) -> str | None:
    """A value as it may be shown, or None: it is long, has several lines, or may be secret."""
    text = value if isinstance(value, str) else str(value)
    if len(text) > MAX_VALUE or "\n" in text or redact_env_value(key, text) != text:
        return None
    return text


def _fields(
    area: str, left: dict[str, Any], right: dict[str, Any], label: str = "{}"
) -> list[Difference]:
    """Two flat maps of settings, key by key."""
    found = []
    for key in sorted(left.keys() | right.keys()):
        if left.get(key) == right.get(key):
            continue
        what = label.format(key)
        if key not in left or key not in right:
            side = left if key in left else right
            shown = _shown(key, side[key])
            found.append(
                Difference(
                    area=area,
                    what=what,
                    only="left" if key in left else "right",
                    left=shown if key in left else None,
                    right=shown if key in right else None,
                )
            )
            continue
        a, b = _shown(key, left[key]), _shown(key, right[key])
        hidden = a is None or b is None
        found.append(
            Difference(
                area=area,
                what=what,
                left=None if hidden else a,
                right=None if hidden else b,
                hidden=hidden and redact_env_value(key, str(left[key])) != str(left[key]),
            )
        )
    return found


def _labels(obj: dict[str, Any]) -> dict[str, Any]:
    labels = (obj.get("metadata") or {}).get("labels") or {}
    return {k: v for k, v in labels.items() if k not in _NOISE_LABELS}


def _template(template: dict[str, Any]) -> spec.Flat:
    flat = spec.flatten(template)
    return {
        path: entry
        for path, entry in flat.items()
        if not (path[:2] == "a/" and path[2:].startswith(_NOISE_ANNOTATIONS))
        and not (path[:2] == "l/" and path[2:] in _NOISE_LABELS)
    }


def _workload(kind: str, left: dict[str, Any], right: dict[str, Any]) -> list[Difference]:
    def settings(obj: dict[str, Any]) -> dict[str, Any]:
        body = obj.get("spec") or {}
        strategy = body.get("strategy") or body.get("updateStrategy") or {}
        found = {
            "Replicas": body.get("replicas"),
            "Update strategy": strategy.get("type"),
            "Schedule": body.get("schedule"),
            "Suspended": body.get("suspend") or None,
            "Service name": body.get("serviceName"),
        }
        return {k: v for k, v in found.items() if v is not None}

    found = _fields("replicas", settings(left), settings(right))
    for detail in spec.diff(
        _template(template_of(kind, left)), _template(template_of(kind, right)), limit=None
    ):
        only: Literal["left", "right"] | None = None
        if detail.action != "changed":
            only = "right" if detail.action == "added" else "left"
        found.append(
            Difference(
                area=detail.part,
                what=detail.what,
                left=detail.before,
                right=detail.after,
                only=only,
                hidden=detail.hidden,
            )
        )
    # The template's labels are compared above; the workload's own are often the same ones.
    seen = {d.what for d in found if d.area == "labels"}
    found += [
        d
        for d in _fields("labels", _labels(left), _labels(right), "Label {}")
        if d.what not in seen
    ]
    return found


def _configmap(left: dict[str, Any], right: dict[str, Any]) -> list[Difference]:
    """Key by key, by fingerprint. A value is shown when it is short and does not look secret."""
    prints = config_values(left), config_values(right)
    values = [{**(cm.get("data") or {}), **(cm.get("binaryData") or {})} for cm in (left, right)]
    binary = set(left.get("binaryData") or {}) | set(right.get("binaryData") or {})
    found = []
    for key in sorted(prints[0].keys() | prints[1].keys()):
        if prints[0].get(key) == prints[1].get(key):
            continue
        only: Literal["left", "right"] | None = None
        if key not in prints[0] or key not in prints[1]:
            only = "left" if key in prints[0] else "right"
        a = _shown(key, values[0][key]) if key in values[0] and key not in binary else None
        b = _shown(key, values[1][key]) if key in values[1] and key not in binary else None
        both = only is None and a is not None and b is not None
        found.append(
            Difference(
                area="config",
                what=f"Key {key}",
                only=only,
                left=a if both or only == "left" else None,
                right=b if both or only == "right" else None,
                hidden=key not in binary
                and any(redact_env_value(key, v[key]) != v[key] for v in values if key in v),
            )
        )
    return found


def _service(obj: dict[str, Any]) -> dict[str, Any]:
    body = obj.get("spec") or {}
    found: dict[str, Any] = {"Type": body.get("type"), "External name": body.get("externalName")}
    for port in body.get("ports") or []:
        name = port.get("name") or port.get("port")
        target = port.get("targetPort", port.get("port"))
        found[f"Port {name}"] = f"{port.get('port')} to {target}/{port.get('protocol') or 'TCP'}"
    for key, value in (body.get("selector") or {}).items():
        found[f"Selector {key}"] = value
    return {k: v for k, v in found.items() if v is not None}


def _ingress(obj: dict[str, Any]) -> dict[str, Any]:
    body = obj.get("spec") or {}
    found: dict[str, Any] = {"Class": body.get("ingressClassName")}
    for rule in body.get("rules") or []:
        host = rule.get("host") or "any host"
        for path in (rule.get("http") or {}).get("paths") or []:
            service = (path.get("backend") or {}).get("service") or {}
            port = service.get("port") or {}
            to = f"{service.get('name')}:{port.get('number') or port.get('name')}"
            found[f"Route {host}{path.get('path') or '/'}"] = to
    for tls in body.get("tls") or []:
        for host in tls.get("hosts") or []:
            found[f"TLS for {host}"] = (
                f"Secret {tls.get('secretName')}" if tls.get("secretName") else "on"
            )
    return {k: v for k, v in found.items() if v is not None}


def _autoscaler(obj: dict[str, Any]) -> dict[str, Any]:
    body = obj.get("spec") or {}
    target = body.get("scaleTargetRef") or {}
    found: dict[str, Any] = {
        "Scales": f"{target.get('kind')} {target.get('name')}" if target else None,
        "Minimum replicas": body.get("minReplicas"),
        "Maximum replicas": body.get("maxReplicas"),
    }
    for metric in body.get("metrics") or []:
        kind = str(metric.get("type") or "")
        source = metric.get(kind[:1].lower() + kind[1:]) or {}  # "ContainerResource" -> its key
        name = source.get("name") or (source.get("metric") or {}).get("name") or metric.get("type")
        goal = source.get("target") or {}
        value = goal.get("averageUtilization") or goal.get("averageValue") or goal.get("value")
        found[f"Target {name}"] = f"{value}%" if goal.get("averageUtilization") else value
    return {k: v for k, v in found.items() if v is not None}


_SETTINGS = {"Service": _service, "Ingress": _ingress, "HorizontalPodAutoscaler": _autoscaler}
_AREAS = {"Service": "network", "Ingress": "network", "HorizontalPodAutoscaler": "replicas"}
_ORDER = [k.kind for k in KINDS]
_STATES: list[State] = ["different", "only_left", "only_right", "same"]


def _differences(kind: str, left: dict[str, Any], right: dict[str, Any]) -> list[Difference]:
    if kind == "Secret":
        return []  # only that it exists; nothing in it is read
    if kind == "ConfigMap":
        return _configmap(left, right) + _fields(
            "labels", _labels(left), _labels(right), "Label {}"
        )
    if kind in _SETTINGS:
        read = _SETTINGS[kind]
        found = _fields(_AREAS[kind], read(left), read(right))
        return found + _fields("labels", _labels(left), _labels(right), "Label {}")
    return _workload(kind, left, right)


def compare(
    left: Loaded, right: Loaded, names: tuple[str, str]
) -> tuple[list[ObjectDiff], list[str]]:
    """Every object of either side, with how it differs. ``names``: the clusters, for the notes."""
    notes: list[str] = []
    unread = set(left.unread) | set(right.unread)
    plural = {k.kind: k.plural for k in KINDS}
    for kind in sorted(unread, key=_ORDER.index):
        where = [
            name for name, side in zip(names, (left, right), strict=True) if kind in side.unread
        ]
        notes.append(
            f"{plural[kind]} could not be read in {' and '.join(where)}, so they are not compared"
        )
    for kind in sorted((left.cut | right.cut) - unread, key=_ORDER.index):
        notes.append(f"Only the first {LIST_LIMIT} {plural[kind]} of each side are compared")
    found = []
    for key in left.objects.keys() | right.objects.keys():
        kind, name = key
        if kind in unread:
            continue
        a, b = left.objects.get(key), right.objects.get(key)
        if a is None or b is None:
            found.append(
                ObjectDiff(kind=kind, name=name, state="only_right" if a is None else "only_left")
            )
            continue
        differences = _differences(kind, a, b)
        found.append(
            ObjectDiff(
                kind=kind,
                name=name,
                state="different" if differences else "same",
                differences=differences[:MAX_DIFFERENCES],
                more=max(0, len(differences) - MAX_DIFFERENCES),
            )
        )
    found.sort(key=lambda o: (_STATES.index(o.state), _ORDER.index(o.kind), o.name))
    return found, notes


def summarize(left: Side, right: Side, objects: list[ObjectDiff], notes: list[str]) -> Comparison:
    count = {state: sum(o.state == state for o in objects) for state in _STATES}
    return Comparison(
        left=left,
        right=right,
        objects=objects,
        same=count["same"],
        different=count["different"],
        only_left=count["only_left"],
        only_right=count["only_right"],
        notes=notes,
    )


def read_namespaces(
    apis: tuple[ApiClient, ApiClient], namespaces: tuple[str, str]
) -> tuple[Loaded, Loaded]:
    """Both sides of a namespace comparison, read at the same time."""
    with ThreadPoolExecutor(max_workers=2) as pool:
        sides = [
            pool.submit(load_namespace, api, ns) for api, ns in zip(apis, namespaces, strict=True)
        ]
    return sides[0].result(), sides[1].result()


def read_workloads(
    apis: tuple[ApiClient, ApiClient], namespaces: tuple[str, str], kind: Kind, name: str
) -> tuple[Loaded, Loaded]:
    """A workload on both sides, with the ConfigMaps and Secrets either side's pods read: one
    that only staging mounts must show as missing in production."""
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = [
            pool.submit(load_workload, api, kind, ns, name)
            for api, ns in zip(apis, namespaces, strict=True)
        ]
    found = [future.result() for future in first]
    configmaps = found[0][1] | found[1][1]
    secrets = found[0][2] | found[1][2]
    with ThreadPoolExecutor(max_workers=2) as pool:
        second = [
            pool.submit(load_references, api, ns, loaded, configmaps, secrets)
            for api, ns, (loaded, _, _) in zip(apis, namespaces, found, strict=True)
        ]
    for future in second:
        future.result()
    return found[0][0], found[1][0]
