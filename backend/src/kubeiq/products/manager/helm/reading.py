"""Reading Helm's records and the objects of releases as metadata, never their content.

Everything goes through ``read``. It asks for ``PartialObjectMetadataList`` and accepts nothing
else, so an API server that cannot leave the payload out refuses instead of sending it, and it
passes on only the metadata of each item.
"""

import re
from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Literal

from kubernetes.client import ApiClient
from kubernetes.client.exceptions import ApiException

from kubeiq.clusters.kube import HELM_RECORD, request, resource_path
from kubeiq.products.manager.helm.models import Chart, Storage

# No ", application/json" at the end: full objects are never an acceptable answer here.
METADATA = "application/json;as=PartialObjectMetadataList;v=v1;g=meta.k8s.io"

PAGE = 500
MAX_RECORDS = 5000  # per list; a release keeps 10 revisions unless told otherwise
MAX_OBJECTS = 3000  # per kind and list
AT_ONCE = 8

RELEASE_NAME = re.compile(
    r"^(?=.{1,53}$)[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)*$"
)
_NAMESPACE = re.compile(r"^(?=.{1,63}$)[a-z0-9]([a-z0-9-]*[a-z0-9])?$")
_RECORD = re.compile(rf"^{re.escape(HELM_RECORD)}(?P<name>.+)\.v(?P<revision>\d{{1,9}})$")
_STATUSES = {
    "deployed",
    "failed",
    "pending-install",
    "pending-rollback",
    "pending-upgrade",
    "superseded",
    "uninstalled",
    "uninstalling",
}
Key = tuple[str, str]  # namespace, release name


@dataclass(frozen=True)
class KindRef:
    group: str
    version: str
    resource: str
    kind: str
    namespaced: bool = True


# What charts usually install. Custom resources and hooks are not looked for, and the page says so.
OBJECTS = [
    KindRef("apps", "v1", "deployments", "Deployment"),
    KindRef("apps", "v1", "statefulsets", "StatefulSet"),
    KindRef("apps", "v1", "daemonsets", "DaemonSet"),
    KindRef("batch", "v1", "cronjobs", "CronJob"),
    KindRef("batch", "v1", "jobs", "Job"),
    KindRef("", "v1", "services", "Service"),
    KindRef("networking.k8s.io", "v1", "ingresses", "Ingress"),
    KindRef("", "v1", "configmaps", "ConfigMap"),
    KindRef("", "v1", "secrets", "Secret"),
    KindRef("", "v1", "persistentvolumeclaims", "PersistentVolumeClaim"),
    KindRef("autoscaling", "v2", "horizontalpodautoscalers", "HorizontalPodAutoscaler"),
    KindRef("policy", "v1", "poddisruptionbudgets", "PodDisruptionBudget"),
    KindRef("networking.k8s.io", "v1", "networkpolicies", "NetworkPolicy"),
    KindRef("", "v1", "serviceaccounts", "ServiceAccount"),
    KindRef("rbac.authorization.k8s.io", "v1", "roles", "Role"),
    KindRef("rbac.authorization.k8s.io", "v1", "rolebindings", "RoleBinding"),
    KindRef("rbac.authorization.k8s.io", "v1", "clusterroles", "ClusterRole", False),
    KindRef("rbac.authorization.k8s.io", "v1", "clusterrolebindings", "ClusterRoleBinding", False),
]
# Enough to recognise a release and its chart: almost every chart installs one of these.
LISTED = [
    k
    for k in OBJECTS
    if k.group in ("apps", "batch") or k.kind in ("Service", "ConfigMap", "ServiceAccount")
]


@dataclass
class Read:
    """The metadata of one list. ``refused``: the credentials may not list it."""

    items: list[dict[str, Any]] = field(default_factory=list)
    cut: bool = False
    outcome: Literal["read", "refused", "failed"] = "read"


def read(api: ApiClient, path: str, query: list[tuple[str, Any]], most: int) -> Read:
    """All pages of a list up to ``most`` items. A cluster that cannot be reached raises."""
    found = Read()
    token = ""
    while True:
        page = [*query, ("limit", min(PAGE, most))]
        if token:
            page.append(("continue", token))
        try:
            body = request(api, "GET", path, query=page, accept=METADATA)
        except ApiException as exc:
            if exc.status == 401:
                raise
            if exc.status == 404:  # this cluster does not serve the kind
                return found
            if found.items:  # the rest of a long list is gone (410) or failed
                found.cut = True
            else:
                found.outcome = "refused" if exc.status == 403 else "failed"
            return found
        found.items += [item.get("metadata") or {} for item in body.get("items") or []]
        token = (body.get("metadata") or {}).get("continue") or ""
        if not token:
            return found
        if len(found.items) >= most:
            found.cut = True
            return found


def together[T, R](fn: Callable[[T], R], jobs: Iterable[T]) -> list[R]:
    with ThreadPoolExecutor(max_workers=AT_ONCE) as pool:
        return list(pool.map(fn, jobs))


@dataclass(frozen=True)
class Record:
    """One revision of a release, from the labels of its Secret or ConfigMap."""

    key: Key
    storage: Storage
    revision: int
    status: str
    created: datetime | None
    changed: datetime | None


def _time(value: Any) -> datetime | None:
    try:
        found = datetime.fromisoformat(str(value))
    except ValueError:
        return None
    return found if found.tzinfo else found.replace(tzinfo=UTC)


def _unix(value: Any) -> datetime | None:
    try:
        return datetime.fromtimestamp(int(value), UTC)
    except (TypeError, ValueError, OverflowError, OSError):
        return None


def to_record(meta: dict[str, Any], storage: Storage) -> Record | None:
    match = _RECORD.fullmatch(str(meta.get("name") or ""))
    namespace = str(meta.get("namespace") or "")
    if not match or not RELEASE_NAME.fullmatch(match["name"]) or not namespace:
        return None
    labels = meta.get("labels") or {}
    created = _time(meta.get("creationTimestamp"))
    # Helm copies labels from the revision before, so modifiedAt can be older than the record
    # itself. The latest of all that is known is when it last changed.
    times = [
        created,
        _unix(labels.get("createdAt")),
        _unix(labels.get("modifiedAt")),
        *(_time(m.get("time")) for m in meta.get("managedFields") or []),
    ]
    status = str(labels.get("status") or "")
    return Record(
        key=(namespace, match["name"]),
        storage=storage,
        revision=int(match["revision"]),
        status=status if status in _STATUSES else "unknown",
        created=created,
        changed=max((t for t in times if t), default=None),
    )


@dataclass
class Records:
    found: list[Record]
    secrets: list[Literal["read", "refused", "failed"]]  # one per list of Secrets
    configmaps: list[Literal["read", "refused", "failed"]]
    cut: bool


def records(api: ApiClient, namespaces: list[str] | None, name: str | None = None) -> Records:
    """Helm's records in these namespaces (None: the whole cluster), of one release if named."""
    selector = "owner=helm" + (f",name={name}" if name else "")
    jobs: list[tuple[Storage, str | None]] = [
        (storage, namespace)
        for storage in ("secrets", "configmaps")
        for namespace in (namespaces if namespaces is not None else [None])
    ]

    def run(job: tuple[Storage, str | None]) -> Read:
        storage, namespace = job
        query = [("labelSelector", selector)]
        if storage == "secrets":
            query.append(("fieldSelector", "type=helm.sh/release.v1"))
        return read(api, resource_path("", "v1", storage, namespace), query, MAX_RECORDS)

    result = Records([], [], [], False)
    for (storage, _), got in zip(jobs, together(run, jobs), strict=True):
        found = [r for meta in got.items if (r := to_record(meta, storage))]
        if got.cut and found and any(r.key != found[-1].key for r in found):
            # Records come sorted by name, so the last release may lack its newest revision.
            found = [r for r in found if r.key != found[-1].key]
        result.found += found
        result.cut |= got.cut
        (result.secrets if storage == "secrets" else result.configmaps).append(got.outcome)
    return result


@dataclass(frozen=True)
class Owned:
    """An object that Helm installed, and the release it belongs to."""

    release: Key
    kind: KindRef
    namespace: str | None
    name: str
    chart: str | None


@dataclass
class Objects:
    found: list[Owned]
    unchecked: list[str]  # kinds that could not be read
    cut: list[str]  # kinds that were read only in part


def _owned(meta: dict[str, Any], kind: KindRef) -> Owned | None:
    notes = meta.get("annotations") or {}
    name = str(notes.get("meta.helm.sh/release-name") or "")
    namespace = str(notes.get("meta.helm.sh/release-namespace") or "")
    # Whoever may create an object may write anything here.
    if not RELEASE_NAME.fullmatch(name) or not _NAMESPACE.fullmatch(namespace):
        return None
    chart = (meta.get("labels") or {}).get("helm.sh/chart")
    return Owned((namespace, name), kind, meta.get("namespace"), str(meta.get("name")), chart)


def objects(api: ApiClient, jobs: list[tuple[KindRef, str | None]]) -> Objects:
    """The objects Helm installed, per kind and namespace (None: everywhere)."""
    query = [("labelSelector", "app.kubernetes.io/managed-by=Helm")]

    def run(job: tuple[KindRef, str | None]) -> Read:
        kind, namespace = job
        path = resource_path(kind.group, kind.version, kind.resource, namespace)
        return read(api, path, query, MAX_OBJECTS)

    found: dict[tuple[str, str | None, str], Owned] = {}
    unchecked: dict[str, None] = {}
    cut: dict[str, None] = {}
    for (kind, _), got in zip(jobs, together(run, jobs), strict=True):
        for meta in got.items:
            if owned := _owned(meta, kind):
                found[(kind.kind, owned.namespace, owned.name)] = owned
        if got.outcome != "read":
            unchecked[kind.kind] = None
        if got.cut:
            cut[kind.kind] = None
    return Objects(list(found.values()), list(unchecked), list(cut))


_CHART = re.compile(r"^(?P<name>.+?)-(?P<version>v?\d+\.\d+.*)$")
_LABEL_LIMIT = 63  # charts cut the label to what a label may hold, so a full one may lack its end


def to_chart(label: str) -> Chart:
    match = _CHART.fullmatch(label)
    if not match or len(label) >= _LABEL_LIMIT:
        return Chart(label=label, name=match["name"] if match else label, version=None)
    # "+" is not allowed in a label; charts write "_" for it.
    return Chart(label=label, name=match["name"], version=match["version"].replace("_", "+"))


def charts(owned: Iterable[Owned]) -> list[Chart]:
    return [to_chart(label) for label in sorted({o.chart for o in owned if o.chart})]
