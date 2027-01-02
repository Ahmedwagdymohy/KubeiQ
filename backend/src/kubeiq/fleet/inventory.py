"""What each cluster is: version, nodes, where it runs and the add-ons found in it.

Add-ons are recognised by the image a Deployment, DaemonSet or StatefulSet runs, never by a name
alone, and the version is that image's tag. What cannot be read is "not known"; what was looked
for and is not there is "not found". Nothing is guessed.
"""

import re
import time
from concurrent.futures import Future, ThreadPoolExecutor, wait
from typing import Any, NamedTuple

from kubernetes.client import ApiClient
from pydantic import BaseModel, Field

from kubeiq.clusters.base import ClusterStatus
from kubeiq.clusters.errors import describe_error
from kubeiq.clusters.kube import METADATA_LIST, TABLE, request, resource_path
from kubeiq.detectors.commands import image_repository
from kubeiq.fleet.clusters import REQUEST_TIMEOUT, SLOW, Deadline, FleetCluster

CLUSTER_SECONDS = 12.0
LIST_LIMIT = 5000
CACHE_SECONDS = 60.0
MAX_VERSIONS = 4


class Slot(BaseModel):
    """A row every cluster answers, found or not: "Ingress controller", "cert-manager"."""

    id: str
    label: str


# What a platform team asks of every cluster. Other add-ons are listed where they are found.
SLOTS = [
    Slot(id="ingress", label="Ingress controller"),
    Slot(id="network", label="Network plugin"),
    Slot(id="cert-manager", label="cert-manager"),
    Slot(id="argo-cd", label="Argo CD"),
    Slot(id="flux", label="Flux"),
    Slot(id="metrics-server", label="metrics-server"),
    Slot(id="prometheus", label="Prometheus"),
]


class Rule(NamedTuple):
    id: str
    name: str
    slot: str  # one of SLOTS, or its own id
    images: tuple[str, ...] = ()  # matched at the end of the image's repository
    crds: tuple[str, ...] = ()  # definitions that show it is installed when no workload does
    # The add-on's own version, where its objects carry one that differs from the image tag.
    version_annotation: str | None = None
    version_label: str | None = None
    # Set when the image is one part of the add-on with a version of its own: without the label
    # the tag is shown with this name ("source-controller v1.4.1"), not as the add-on's version.
    component: str | None = None


def _rule(id: str, name: str, *images: str, slot: str | None = None, **more: Any) -> Rule:
    return Rule(id=id, name=name, slot=slot or id, images=images, **more)


RULES = [
    _rule(
        "ingress-nginx",
        "ingress-nginx",
        "ingress-nginx/controller",
        "nginx-ingress-controller",
        slot="ingress",
    ),
    _rule("nginx-ingress", "NGINX Ingress Controller", "nginx/nginx-ingress", slot="ingress"),
    _rule("traefik", "Traefik", "traefik", slot="ingress"),
    _rule("contour", "Contour", "projectcontour/contour", slot="ingress"),
    _rule(
        "haproxy-ingress",
        "HAProxy Ingress",
        "haproxytech/kubernetes-ingress",
        "haproxy-ingress",
        slot="ingress",
    ),
    _rule("kong", "Kong Ingress Controller", "kong/kubernetes-ingress-controller", slot="ingress"),
    _rule(
        "aws-load-balancer-controller",
        "AWS Load Balancer Controller",
        "aws-load-balancer-controller",
        slot="ingress",
    ),
    _rule("envoy-gateway", "Envoy Gateway", "envoyproxy/gateway", slot="ingress"),
    _rule("calico", "Calico", "calico/node", "calico-node", slot="network"),
    _rule("cilium", "Cilium", "cilium/cilium", "cilium/cilium-generic", slot="network"),
    _rule(
        "flannel",
        "Flannel",
        "flannel/flannel",
        "flannelcni/flannel",
        "coreos/flannel",
        slot="network",
    ),
    _rule("kindnet", "kindnet", "kindnetd", slot="network"),
    _rule("weave", "Weave Net", "weave-kube", slot="network"),
    _rule("aws-vpc-cni", "Amazon VPC CNI", "amazon-k8s-cni", slot="network"),
    _rule("azure-cni", "Azure CNI", "azure-cni", "azure-cns", slot="network"),
    _rule(
        "antrea",
        "Antrea",
        "antrea/antrea-agent-ubuntu",
        "antrea/antrea-ubuntu",
        "antrea-agent",
        slot="network",
    ),
    _rule("kube-router", "kube-router", "kube-router", slot="network"),
    _rule(
        "cert-manager",
        "cert-manager",
        "cert-manager-controller",
        crds=("certificates.cert-manager.io",),
    ),
    _rule("argo-cd", "Argo CD", "argoproj/argocd", crds=("applications.argoproj.io",)),
    _rule(
        "flux",
        "Flux",
        "fluxcd/source-controller",
        crds=("gitrepositories.source.toolkit.fluxcd.io",),
        version_label="app.kubernetes.io/version",
        component="source-controller",
    ),
    _rule("metrics-server", "metrics-server", "metrics-server"),
    _rule(
        "prometheus",
        "Prometheus",
        "prometheus/prometheus",
        crds=("prometheuses.monitoring.coreos.com",),
    ),
    _rule("prometheus-operator", "Prometheus Operator", "prometheus-operator/prometheus-operator"),
    _rule("kube-state-metrics", "kube-state-metrics", "kube-state-metrics"),
    _rule("grafana", "Grafana", "grafana/grafana"),
    _rule("coredns", "CoreDNS", "coredns", "coredns/coredns"),
    _rule("external-dns", "ExternalDNS", "external-dns"),
    _rule("cluster-autoscaler", "Cluster Autoscaler", "cluster-autoscaler"),
    _rule(
        "karpenter",
        "Karpenter",
        "karpenter/controller",
        "karpenter/karpenter",
        crds=("nodepools.karpenter.sh",),
    ),
    _rule("keda", "KEDA", "kedacore/keda", crds=("scaledobjects.keda.sh",)),
    _rule("istio", "Istio", "istio/pilot", crds=("virtualservices.networking.istio.io",)),
    _rule("linkerd", "Linkerd", "linkerd/controller", "linkerd/proxy-injector"),
    _rule("kyverno", "Kyverno", "kyverno/kyverno", crds=("clusterpolicies.kyverno.io",)),
    _rule(
        "gatekeeper",
        "Gatekeeper",
        "openpolicyagent/gatekeeper",
        crds=("constrainttemplates.templates.gatekeeper.sh",),
    ),
    _rule(
        "external-secrets",
        "External Secrets",
        "external-secrets/external-secrets",
        crds=("externalsecrets.external-secrets.io",),
    ),
    _rule(
        "sealed-secrets", "Sealed Secrets", "sealed-secrets-controller", "sealed-secrets/controller"
    ),
    _rule(
        "argo-rollouts", "Argo Rollouts", "argoproj/argo-rollouts", crds=("rollouts.argoproj.io",)
    ),
    _rule("falco", "Falco", "falcosecurity/falco", "falcosecurity/falco-no-driver"),
    _rule(
        "trivy-operator", "Trivy Operator", "aquasecurity/trivy-operator", "aquasec/trivy-operator"
    ),
    _rule("velero", "Velero", "velero/velero"),
    _rule(
        "gateway-api",
        "Gateway API",
        crds=("gateways.gateway.networking.k8s.io",),
        version_annotation="gateway.networking.k8s.io/bundle-version",
    ),
]

WORKLOADS = (("apps", "deployments"), ("apps", "daemonsets"), ("apps", "statefulsets"))
_VERSION = re.compile(r"^v?\d+(\.\d+)*([.+_-][0-9A-Za-z.+_-]*)?$")


class Addon(BaseModel):
    id: str
    name: str
    slot: str
    versions: list[str] = Field(default_factory=list)  # empty: found, the version is not known
    where: str | None = None  # "ingress-nginx/ingress-nginx-controller"
    note: str | None = None


class ClusterInventory(BaseModel):
    cluster_id: str
    name: str
    method: str
    reachable: bool
    error: str | None = None
    version: str | None = None
    provider: str | None = None  # where it runs, when the cluster says so
    nodes: int | None = None
    nodes_ready: int | None = None
    # None: the caller may not read the whole cluster, or nothing could be read.
    addons: list[Addon] | None = None
    # False: part of the cluster could not be read, so an add-on that is not listed is "not
    # known", not "not found".
    complete: bool = False
    limited: bool = False  # the caller reads only some namespaces: nodes and add-ons are not theirs


class Inventory(BaseModel):
    slots: list[Slot]
    clusters: list[ClusterInventory]


def image_version(image: str) -> str | None:
    """The tag, when it reads as a version. ``latest``, a bare digest or a branch name say
    nothing about what runs."""
    tag = image.split("@", 1)[0][len(image_repository(image)) :].lstrip(":")
    return tag if tag and _VERSION.fullmatch(tag) else None


def _matches(rule: Rule, repository: str) -> bool:
    return any(repository == end or repository.endswith(f"/{end}") for end in rule.images)


class Workload(NamedTuple):
    namespace: str
    name: str
    images: list[str]
    labels: dict[str, str]


def _workloads(table: dict[str, Any]) -> list[Workload]:
    """Rows of a Table answer for a workload kind. The server prints the images in a column."""
    columns = [str(c.get("name", "")).lower() for c in table.get("columnDefinitions") or []]
    if "images" not in columns:
        raise LookupError("no images column")
    at = columns.index("images")
    found = []
    for row in table.get("rows") or []:
        meta = (row.get("object") or {}).get("metadata") or {}
        cells = row.get("cells") or []
        images = str(cells[at]) if at < len(cells) and cells[at] else ""
        found.append(
            Workload(
                namespace=meta.get("namespace") or "",
                name=meta.get("name") or "",
                images=[i.strip() for i in images.split(",") if i.strip()],
                labels=meta.get("labels") or {},
            )
        )
    return found


def detect(workloads: list[Workload], crds: dict[str, dict[str, str]]) -> list[Addon]:
    """The add-ons these workloads and definitions show. ``crds``: name -> annotations."""
    found: list[Addon] = []
    for rule in RULES:
        versions: list[str] = []
        where: str | None = None
        seen = False
        for workload in workloads:
            ours = [i for i in workload.images if _matches(rule, image_repository(i))]
            if not ours:
                continue
            seen = True
            where = where or f"{workload.namespace}/{workload.name}"
            own = workload.labels.get(rule.version_label) if rule.version_label else None
            tags = [v for i in ours if (v := image_version(i))]
            if rule.component:
                tags = [f"{rule.component} {v}" for v in tags]
            for version in [own] if own else tags:
                if version not in versions:
                    versions.append(version)
        defined = [name for name in rule.crds if name in crds]
        if not seen and not defined:
            continue
        note = None
        if not seen:
            note = "Its definitions are installed; no workload of it was found"
            own = crds[defined[0]].get(rule.version_annotation or "")
            versions = [own] if own else []
        found.append(
            Addon(
                id=rule.id,
                name=rule.name,
                slot=rule.slot,
                versions=sorted(versions)[:MAX_VERSIONS],
                where=where,
                note=note if rule.images else None,
            )
        )
    return found


_BY_VERSION = (
    ("-gke.", "GKE"),
    ("-eks-", "EKS"),
    ("+k3s", "K3s"),
    ("+rke2", "RKE2"),
    ("+k0s", "k0s"),
)
_BY_LABEL = (
    ("cloud.google.com/gke-nodepool", "GKE"),
    ("eks.amazonaws.com/nodegroup", "EKS"),
    ("eks.amazonaws.com/compute-type", "EKS"),
    ("kubernetes.azure.com/cluster", "AKS"),
    ("node.openshift.io/os_id", "OpenShift"),
    ("minikube.k8s.io/name", "minikube"),
    ("doks.digitalocean.com/node-pool", "DigitalOcean"),
)
_BY_PROVIDER_ID = (
    ("kind://", "kind"),
    ("k3s://", "K3s"),
    ("gce://", "Google Cloud"),
    ("aws://", "AWS"),
    ("azure://", "Azure"),
    ("digitalocean://", "DigitalOcean"),
    ("openstack://", "OpenStack"),
    ("vsphere://", "vSphere"),
)


def provider(
    version: str | None, labels: list[dict[str, str]], provider_id: str | None
) -> str | None:
    """Where the cluster runs, from what it says about itself: its version string, then node
    labels a managed service sets, then the node's provider id. None: it does not say."""
    for mark, name in _BY_VERSION:
        if mark in (version or ""):
            return name
    for label, name in _BY_LABEL:
        if any(label in node for node in labels):
            return name
    for start, name in _BY_PROVIDER_ID:
        if (provider_id or "").startswith(start):
            return name
    return None


def _nodes(table: dict[str, Any]) -> tuple[int, int, list[dict[str, str]]]:
    columns = [str(c.get("name", "")).lower() for c in table.get("columnDefinitions") or []]
    at = columns.index("status") if "status" in columns else None
    rows = table.get("rows") or []
    ready = 0
    labels = []
    for row in rows:
        cells = row.get("cells") or []
        state = str(cells[at]) if at is not None and at < len(cells) else ""
        ready += "Ready" in state.split(",")  # "Ready,SchedulingDisabled"; not "NotReady"
        labels.append(((row.get("object") or {}).get("metadata") or {}).get("labels") or {})
    return len(rows), ready, labels


_cache: dict[str, tuple[float, ClusterInventory]] = {}


def forget() -> None:
    _cache.clear()


def cached(cluster_id: str) -> ClusterInventory | None:
    entry = _cache.get(cluster_id)
    return entry[1] if entry and time.monotonic() - entry[0] < CACHE_SECONDS else None


def unreachable(cluster: FleetCluster, error: str, version: str | None = None) -> ClusterInventory:
    return ClusterInventory(
        cluster_id=cluster.id,
        name=cluster.name,
        method=cluster.info.method.value,
        reachable=False,
        error=error,
        version=version,
    )


def for_member(cluster: FleetCluster, status: ClusterStatus) -> ClusterInventory:
    """All that someone who reads only some namespaces gets: the row, and the version."""
    return ClusterInventory(
        cluster_id=cluster.id,
        name=cluster.name,
        method=cluster.info.method.value,
        reachable=status.reachable,
        error=None if status.reachable else status.error,
        version=status.version,
        limited=True,
    )


def read_cluster(
    cluster: FleetCluster, api: ApiClient, status: ClusterStatus, deadline: Deadline
) -> ClusterInventory:
    """Six light requests at once: nodes as a table, one node in full, three workload tables and
    the names of the definitions. Whatever does not answer is left as not known."""

    def table(group: str, resource: str) -> Any:
        path = resource_path(group, "v1", resource)
        query = [("limit", LIST_LIMIT)]
        return request(api, "GET", path, query=query, accept=TABLE, timeout=REQUEST_TIMEOUT)

    def one_node() -> Any:
        path = resource_path("", "v1", "nodes")
        return request(api, "GET", path, query=[("limit", 1)], timeout=REQUEST_TIMEOUT)

    def definitions() -> Any:
        path = resource_path("apiextensions.k8s.io", "v1", "customresourcedefinitions")
        query = [("limit", LIST_LIMIT)]
        return request(api, "GET", path, query=query, accept=METADATA_LIST, timeout=REQUEST_TIMEOUT)

    pool = ThreadPoolExecutor(max_workers=6)
    try:
        nodes = pool.submit(table, "", "nodes")
        first = pool.submit(one_node)
        lists = [pool.submit(table, group, resource) for group, resource in WORKLOADS]
        crds = pool.submit(definitions)
        wait([nodes, first, *lists, crds], timeout=deadline.left)
    finally:
        pool.shutdown(wait=False, cancel_futures=True)

    problems: list[str] = []

    def answer(future: Future[Any]) -> Any:
        if not future.done() or future.cancelled():
            problems.append(SLOW)
            return None
        if exc := future.exception():
            problems.append(describe_error(exc) if isinstance(exc, Exception) else SLOW)
            return None
        return future.result()

    found = ClusterInventory(
        cluster_id=cluster.id,
        name=cluster.name,
        method=cluster.info.method.value,
        reachable=True,
        version=status.version,
    )
    labels: list[dict[str, str]] = []
    if (node_table := answer(nodes)) is not None:
        found.nodes, found.nodes_ready, labels = _nodes(node_table)
    items = (answer(first) or {}).get("items") or []
    provider_id = ((items[0].get("spec") or {}).get("providerID")) if items else None
    found.provider = provider(status.version, labels, provider_id)

    before = len(problems)
    workloads: list[Workload] = []
    for future in lists:
        if (workload_table := answer(future)) is not None:
            if (workload_table.get("metadata") or {}).get("continue"):
                problems.append(
                    f"Has more than {LIST_LIMIT} workloads of a kind; not all were read"
                )
            try:
                workloads += _workloads(workload_table)
            except LookupError:
                problems.append("This cluster does not list the images of its workloads")
    crd_names: dict[str, dict[str, str]] = {}
    for item in (answer(crds) or {}).get("items") or []:
        meta = item.get("metadata") or {}
        if meta.get("name"):
            crd_names[meta["name"]] = meta.get("annotations") or {}
    found.complete = len(problems) == before
    # Nothing at all could be read: say so, instead of an empty list that reads as "none".
    found.addons = (
        None
        if not found.complete and not workloads and not crd_names
        else detect(workloads, crd_names)
    )
    found.error = problems[0] if problems else None
    if found.complete and found.nodes is not None:
        _cache[cluster.id] = (time.monotonic(), found)
    return found
