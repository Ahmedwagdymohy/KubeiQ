"""What Upgrade Advisor knows about Kubernetes and its add-ons.

Written from the projects' own pages, named beside each table. Facts only: nothing here is copied
from another tool. Each table says the day it was read against its source, and the product shows
that day with a link to the source, so a reader knows how far to trust it. When a table does not
cover a version, the product says so and never guesses.

What nobody read against its source is not shown as a fact: the providers' support calendars and
prices stay hidden unless ``KUBEIQ_UPGRADE_PROVIDER_DATES`` is on, and add-ons KubeiQ has no rule
for carry no link.
"""

from dataclasses import dataclass

# --- Kubernetes APIs that were removed --------------------------------------------------------
# Compared with the guide's source on the day below, row by row (group/version, kinds and the
# release that stopped serving them): the same 26 rows. Its newest "removed APIs" section was
# v1.32.
APIS_SOURCE = "https://kubernetes.io/docs/reference/using-api/deprecation-guide/"
APIS_CHECKED = "2026-12-31"
APIS_COVER = (1, 32)  # removals up to and including this release are listed


@dataclass(frozen=True)
class RemovedApi:
    group: str
    version: str
    kinds: tuple[str, ...]
    removed_in: tuple[int, int]
    replacement: str | None  # the apiVersion to move to; None when there is none
    note: str = ""

    @property
    def api_version(self) -> str:
        return f"{self.group}/{self.version}" if self.group else self.version


_PSP = "There is no replacement. Use Pod Security Admission or a policy engine"
REMOVED_APIS: tuple[RemovedApi, ...] = (
    RemovedApi(
        "extensions", "v1beta1", ("Deployment", "DaemonSet", "ReplicaSet"), (1, 16), "apps/v1"
    ),
    RemovedApi("extensions", "v1beta1", ("NetworkPolicy",), (1, 16), "networking.k8s.io/v1"),
    RemovedApi("extensions", "v1beta1", ("PodSecurityPolicy",), (1, 16), None, _PSP),
    RemovedApi("apps", "v1beta1", ("Deployment", "StatefulSet", "ReplicaSet"), (1, 16), "apps/v1"),
    RemovedApi(
        "apps",
        "v1beta2",
        ("Deployment", "DaemonSet", "StatefulSet", "ReplicaSet"),
        (1, 16),
        "apps/v1",
    ),
    RemovedApi("extensions", "v1beta1", ("Ingress",), (1, 22), "networking.k8s.io/v1"),
    RemovedApi(
        "networking.k8s.io", "v1beta1", ("Ingress", "IngressClass"), (1, 22), "networking.k8s.io/v1"
    ),
    RemovedApi(
        "rbac.authorization.k8s.io",
        "v1beta1",
        ("ClusterRole", "ClusterRoleBinding", "Role", "RoleBinding"),
        (1, 22),
        "rbac.authorization.k8s.io/v1",
    ),
    RemovedApi(
        "admissionregistration.k8s.io",
        "v1beta1",
        ("MutatingWebhookConfiguration", "ValidatingWebhookConfiguration"),
        (1, 22),
        "admissionregistration.k8s.io/v1",
    ),
    RemovedApi(
        "apiextensions.k8s.io",
        "v1beta1",
        ("CustomResourceDefinition",),
        (1, 22),
        "apiextensions.k8s.io/v1",
    ),
    RemovedApi(
        "apiregistration.k8s.io", "v1beta1", ("APIService",), (1, 22), "apiregistration.k8s.io/v1"
    ),
    RemovedApi(
        "certificates.k8s.io",
        "v1beta1",
        ("CertificateSigningRequest",),
        (1, 22),
        "certificates.k8s.io/v1",
    ),
    RemovedApi("coordination.k8s.io", "v1beta1", ("Lease",), (1, 22), "coordination.k8s.io/v1"),
    RemovedApi(
        "authentication.k8s.io", "v1beta1", ("TokenReview",), (1, 22), "authentication.k8s.io/v1"
    ),
    RemovedApi(
        "authorization.k8s.io",
        "v1beta1",
        (
            "LocalSubjectAccessReview",
            "SelfSubjectAccessReview",
            "SubjectAccessReview",
            "SelfSubjectRulesReview",
        ),
        (1, 22),
        "authorization.k8s.io/v1",
    ),
    RemovedApi("scheduling.k8s.io", "v1beta1", ("PriorityClass",), (1, 22), "scheduling.k8s.io/v1"),
    RemovedApi(
        "storage.k8s.io",
        "v1beta1",
        ("CSIDriver", "CSINode", "StorageClass", "VolumeAttachment"),
        (1, 22),
        "storage.k8s.io/v1",
    ),
    RemovedApi("batch", "v1beta1", ("CronJob",), (1, 25), "batch/v1"),
    RemovedApi("discovery.k8s.io", "v1beta1", ("EndpointSlice",), (1, 25), "discovery.k8s.io/v1"),
    RemovedApi("events.k8s.io", "v1beta1", ("Event",), (1, 25), "events.k8s.io/v1"),
    RemovedApi("autoscaling", "v2beta1", ("HorizontalPodAutoscaler",), (1, 25), "autoscaling/v2"),
    RemovedApi("policy", "v1beta1", ("PodDisruptionBudget",), (1, 25), "policy/v1"),
    RemovedApi("policy", "v1beta1", ("PodSecurityPolicy",), (1, 25), None, _PSP),
    RemovedApi("node.k8s.io", "v1beta1", ("RuntimeClass",), (1, 25), "node.k8s.io/v1"),
    RemovedApi("autoscaling", "v2beta2", ("HorizontalPodAutoscaler",), (1, 26), "autoscaling/v2"),
    RemovedApi(
        "flowcontrol.apiserver.k8s.io",
        "v1beta1",
        ("FlowSchema", "PriorityLevelConfiguration"),
        (1, 26),
        "flowcontrol.apiserver.k8s.io/v1",
    ),
    RemovedApi("storage.k8s.io", "v1beta1", ("CSIStorageCapacity",), (1, 27), "storage.k8s.io/v1"),
    RemovedApi(
        "flowcontrol.apiserver.k8s.io",
        "v1beta2",
        ("FlowSchema", "PriorityLevelConfiguration"),
        (1, 29),
        "flowcontrol.apiserver.k8s.io/v1",
    ),
    RemovedApi(
        "flowcontrol.apiserver.k8s.io",
        "v1beta3",
        ("FlowSchema", "PriorityLevelConfiguration"),
        (1, 32),
        "flowcontrol.apiserver.k8s.io/v1",
    ),
)

# Deprecated with no removal announced: (apiVersion, resource) -> what to use. That they are
# deprecated is the API server's own word (its counter names them); this only adds what to use.
# Not checked recently against a page, and no date is shown for it: for Endpoints see
# https://kubernetes.io/docs/reference/kubernetes-api/service-resources/endpoints-v1/
DEPRECATED: dict[tuple[str, str], str] = {
    ("v1", "endpoints"): "discovery.k8s.io/v1 EndpointSlice",
    ("v1", "componentstatuses"): "the components' own health endpoints",
}

# Where each kind lives today, to list its objects: kind -> (group, resource, namespaced).
KIND_HOME: dict[str, tuple[str, str, bool]] = {
    "Deployment": ("apps", "deployments", True),
    "DaemonSet": ("apps", "daemonsets", True),
    "StatefulSet": ("apps", "statefulsets", True),
    "ReplicaSet": ("apps", "replicasets", True),
    "NetworkPolicy": ("networking.k8s.io", "networkpolicies", True),
    "Ingress": ("networking.k8s.io", "ingresses", True),
    "IngressClass": ("networking.k8s.io", "ingressclasses", False),
    "ClusterRole": ("rbac.authorization.k8s.io", "clusterroles", False),
    "ClusterRoleBinding": ("rbac.authorization.k8s.io", "clusterrolebindings", False),
    "Role": ("rbac.authorization.k8s.io", "roles", True),
    "RoleBinding": ("rbac.authorization.k8s.io", "rolebindings", True),
    "MutatingWebhookConfiguration": (
        "admissionregistration.k8s.io",
        "mutatingwebhookconfigurations",
        False,
    ),
    "ValidatingWebhookConfiguration": (
        "admissionregistration.k8s.io",
        "validatingwebhookconfigurations",
        False,
    ),
    "CustomResourceDefinition": ("apiextensions.k8s.io", "customresourcedefinitions", False),
    "APIService": ("apiregistration.k8s.io", "apiservices", False),
    "PriorityClass": ("scheduling.k8s.io", "priorityclasses", False),
    "CSIDriver": ("storage.k8s.io", "csidrivers", False),
    "CSINode": ("storage.k8s.io", "csinodes", False),
    "CSIStorageCapacity": ("storage.k8s.io", "csistoragecapacities", True),
    "VolumeAttachment": ("storage.k8s.io", "volumeattachments", False),
    "CertificateSigningRequest": ("certificates.k8s.io", "certificatesigningrequests", False),
    "Lease": ("coordination.k8s.io", "leases", True),
    "EndpointSlice": ("discovery.k8s.io", "endpointslices", True),
    "StorageClass": ("storage.k8s.io", "storageclasses", False),
    "CronJob": ("batch", "cronjobs", True),
    "HorizontalPodAutoscaler": ("autoscaling", "horizontalpodautoscalers", True),
    "PodDisruptionBudget": ("policy", "poddisruptionbudgets", True),
    "RuntimeClass": ("node.k8s.io", "runtimeclasses", False),
    "FlowSchema": ("flowcontrol.apiserver.k8s.io", "flowschemas", False),
    "PriorityLevelConfiguration": (
        "flowcontrol.apiserver.k8s.io",
        "prioritylevelconfigurations",
        False,
    ),
}

# Kinds that no version serves any more. Where one still exists, every object of it is in the
# way: kind -> (group, last version, resource, namespaced).
GONE: dict[str, tuple[str, str, str, bool]] = {
    "PodSecurityPolicy": ("policy", "v1beta1", "podsecuritypolicies", False),
}
# Kinds with no objects to read: a review is asked and answered, never stored, and events are
# written by components and gone within the hour. Old clients of these show in the API server's
# count of calls to deprecated APIs, which the advisor reads; when it cannot, it says so.
COUNTED_ONLY = frozenset(
    {
        "Event",
        "TokenReview",
        "LocalSubjectAccessReview",
        "SelfSubjectAccessReview",
        "SubjectAccessReview",
        "SelfSubjectRulesReview",
    }
)
COUNTED_RESOURCES: dict[str, str] = {
    "Event": "events",
    "TokenReview": "tokenreviews",
    "LocalSubjectAccessReview": "localsubjectaccessreviews",
    "SelfSubjectAccessReview": "selfsubjectaccessreviews",
    "SubjectAccessReview": "subjectaccessreviews",
    "SelfSubjectRulesReview": "selfsubjectrulesreviews",
}

# --- Version skew -----------------------------------------------------------------------------
# Source: https://kubernetes.io/releases/version-skew-policy/
# Read against that page on 2026-12-31. A kubelet or kube-proxy may be up to three minor versions
# older than the API server, one older than 1.25 only two, and neither may be newer. The control
# plane is upgraded one minor version at a time.
SKEW_SOURCE = "https://kubernetes.io/releases/version-skew-policy/"
NODE_SKEW = 3
NODE_SKEW_OLD = 2  # for a kubelet or kube-proxy older than ...
NODE_SKEW_SINCE = (1, 25)


def node_skew(component: tuple[int, int]) -> int:
    """How many minor versions this kubelet or kube-proxy may be behind the API server."""
    return NODE_SKEW if component >= NODE_SKEW_SINCE else NODE_SKEW_OLD


# --- Add-ons ----------------------------------------------------------------------------------
# The four rules below were compared with the text at their links on 2026-12-31: the retirement
# announcement (maintenance ends in March 2026), the Cluster Autoscaler README (use the version
# made for the control plane's minor), the version skew policy (kube-proxy: three minors older,
# two before 1.25, never newer) and the metrics-server compatibility matrix (the four rows).
ADDONS_CHECKED = "2026-12-31"


@dataclass(frozen=True)
class Addon:
    id: str
    name: str
    images: tuple[str, ...]  # a part of the image repository that identifies it
    # "match_minor": its minor version must equal the cluster's. "skew": a node component under
    # the version skew policy. "minimum": see ``minimum``. "retired": no longer maintained.
    # "check": KubeiQ has no rule, and says only that it found it.
    rule: str
    link: str | None  # where the rule is written. None: KubeiQ has not read a page for it
    note: str = ""
    # For "minimum": (add-on version, oldest Kubernetes it supports), newest first.
    minimum: tuple[tuple[tuple[int, int], tuple[int, int]], ...] = ()


ADDONS: tuple[Addon, ...] = (
    Addon(
        "ingress-nginx",
        "ingress-nginx",
        ("ingress-nginx/controller",),
        "retired",
        "https://kubernetes.io/blog/2025/11/11/ingress-nginx-retirement/",
        "The Kubernetes project stopped maintaining ingress-nginx in March 2026: no further "
        "releases, bug fixes or security updates. It keeps working, and the project recommends "
        "moving to Gateway API or another ingress controller",
    ),
    Addon(
        "cluster-autoscaler",
        "Cluster Autoscaler",
        ("autoscaling/cluster-autoscaler", "/cluster-autoscaler"),
        "match_minor",
        "https://github.com/kubernetes/autoscaler/tree/master/cluster-autoscaler#releases",
        "Its minor version must be the cluster's minor version. Upgrade it together with the "
        "control plane",
    ),
    Addon(
        "kube-proxy",
        "kube-proxy",
        ("/kube-proxy",),
        "skew",
        "https://kubernetes.io/releases/version-skew-policy/#kube-proxy",
        "It must not be newer than the API server, and may be up to three minor versions older "
        "(two for a kube-proxy older than 1.25)",
    ),
    Addon(
        "metrics-server",
        "metrics-server",
        ("metrics-server/metrics-server", "/metrics-server"),
        "minimum",
        "https://github.com/kubernetes-sigs/metrics-server#compatibility-matrix",
        minimum=(((0, 9), (1, 34)), ((0, 8), (1, 31)), ((0, 7), (1, 27)), ((0, 6), (1, 25))),
    ),
    Addon(
        "cert-manager",
        "cert-manager",
        ("jetstack/cert-manager-controller", "cert-manager/cert-manager-controller"),
        "check",
        None,
    ),
    Addon(
        "aws-load-balancer-controller",
        "AWS Load Balancer Controller",
        ("aws-load-balancer-controller",),
        "check",
        None,
    ),
    Addon(
        "karpenter",
        "Karpenter",
        ("karpenter/controller", "/karpenter"),
        "check",
        None,
    ),
    Addon(
        "external-dns",
        "ExternalDNS",
        ("external-dns/external-dns", "/external-dns"),
        "check",
        None,
    ),
    Addon(
        "argo-cd",
        "Argo CD",
        ("argoproj/argocd", "/argocd"),
        "check",
        None,
    ),
    Addon(
        "istio",
        "Istio",
        ("istio/pilot",),
        "check",
        None,
    ),
    Addon(
        "cilium",
        "Cilium",
        ("cilium/cilium", "cilium/operator"),
        "check",
        None,
    ),
    Addon(
        "calico",
        "Calico",
        ("calico/node",),
        "check",
        None,
    ),
    Addon(
        "kube-state-metrics",
        "kube-state-metrics",
        ("kube-state-metrics/kube-state-metrics",),
        "check",
        None,
    ),
    Addon(
        "keda",
        "KEDA",
        ("kedacore/keda",),
        "check",
        None,
    ),
)

# --- Managed Kubernetes: support windows and what staying behind costs ------------------------
# Not read against the providers' pages by anyone: written from memory in 2026-06. The product
# shows none of it unless KUBEIQ_UPGRADE_PROVIDER_DATES is on, and then says "as of" that month.
SUPPORT_AS_OF = "2026-06"


@dataclass(frozen=True)
class Provider:
    id: str
    name: str
    standard_per_hour: float  # the control-plane fee in standard support, USD
    extended_per_hour: float  # the fee once the version is in extended support, USD
    link: str
    note: str
    # version -> (end of standard support, end of extended support), ISO dates
    calendar: dict[tuple[int, int], tuple[str, str]]


PROVIDERS: tuple[Provider, ...] = (
    Provider(
        "eks",
        "Amazon EKS",
        0.10,
        0.60,
        "https://docs.aws.amazon.com/eks/latest/userguide/kubernetes-versions.html",
        "A version gets 14 months of standard support, then 12 months of extended support at "
        "six times the price. After that AWS upgrades the cluster for you",
        {
            (1, 29): ("2025-03-23", "2026-03-23"),
            (1, 30): ("2025-07-23", "2026-07-23"),
            (1, 31): ("2025-11-26", "2026-11-26"),
            (1, 32): ("2026-03-23", "2027-03-23"),
            (1, 33): ("2026-07-29", "2027-07-29"),
        },
    ),
    Provider(
        "gke",
        "Google Kubernetes Engine",
        0.10,
        0.60,
        "https://cloud.google.com/kubernetes-engine/docs/release-schedule",
        "A minor version gets 14 months of standard support. Clusters on the Extended channel "
        "can stay up to 24 months and pay an extra fee per cluster during the extended period",
        {},
    ),
    Provider(
        "aks",
        "Azure Kubernetes Service",
        0.10,
        0.60,
        "https://learn.microsoft.com/azure/aks/supported-kubernetes-versions",
        "A minor version is supported for about 12 months. Long-term support needs the Premium "
        "tier, on the versions Azure marks as LTS",
        {},
    ),
)
HOURS_PER_MONTH = 730
