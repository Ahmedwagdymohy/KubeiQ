"""What Upgrade Advisor knows about Kubernetes and its add-ons.

Written from the projects' own pages, named beside each table. Facts only: nothing here is copied
from another tool. Each table says when it was last checked, and the product shows that date, so a
reader knows how far to trust it. When a table does not cover a version, the product says "not in
KubeiQ's data" and never guesses.
"""

from dataclasses import dataclass

# --- Kubernetes APIs that were removed --------------------------------------------------------
# Source: https://kubernetes.io/docs/reference/using-api/deprecation-guide/
APIS_CHECKED = "2026-06"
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

# Deprecated with no removal announced: (apiVersion, resource) -> what to use.
DEPRECATED: dict[tuple[str, str], str] = {
    ("v1", "endpoints"): "discovery.k8s.io/v1 EndpointSlice",  # deprecated in 1.33
    ("v1", "componentstatuses"): "the components' own health endpoints",  # deprecated in 1.19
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

# --- Version skew -----------------------------------------------------------------------------
# Source: https://kubernetes.io/releases/version-skew-policy/
# A kubelet may be up to three minor versions older than the API server (two before 1.28), and
# never newer. The control plane is upgraded one minor version at a time.
KUBELET_SKEW = 3
KUBELET_SKEW_BEFORE_1_28 = 2

# --- Add-ons ----------------------------------------------------------------------------------
ADDONS_CHECKED = "2026-06"


@dataclass(frozen=True)
class Addon:
    id: str
    name: str
    images: tuple[str, ...]  # a part of the image repository that identifies it
    # "match_minor": its minor version must equal the cluster's. "skew": a node component under
    # the version skew policy. "minimum": see ``minimum``. "retired": no longer maintained.
    # "check": KubeiQ has no rule; the page links to the project's own table.
    rule: str
    link: str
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
        "The Kubernetes project retired ingress-nginx in March 2026: no more releases and no "
        "security fixes. Plan a move to Gateway API or another ingress controller before you "
        "upgrade further",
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
        "It must not be newer than the API server and may be up to three minor versions older",
    ),
    Addon(
        "metrics-server",
        "metrics-server",
        ("metrics-server/metrics-server", "/metrics-server"),
        "minimum",
        "https://github.com/kubernetes-sigs/metrics-server#compatibility-matrix",
        minimum=(((0, 8), (1, 31)), ((0, 7), (1, 27)), ((0, 6), (1, 19))),
    ),
    Addon(
        "cert-manager",
        "cert-manager",
        ("jetstack/cert-manager-controller", "cert-manager/cert-manager-controller"),
        "check",
        "https://cert-manager.io/docs/releases/#kubernetes-supported-versions",
    ),
    Addon(
        "aws-load-balancer-controller",
        "AWS Load Balancer Controller",
        ("aws-load-balancer-controller",),
        "check",
        "https://kubernetes-sigs.github.io/aws-load-balancer-controller/latest/deploy/installation/#supported-kubernetes-versions",
    ),
    Addon(
        "karpenter",
        "Karpenter",
        ("karpenter/controller", "/karpenter"),
        "check",
        "https://karpenter.sh/docs/upgrading/compatibility/",
    ),
    Addon(
        "external-dns",
        "ExternalDNS",
        ("external-dns/external-dns", "/external-dns"),
        "check",
        "https://github.com/kubernetes-sigs/external-dns#kubernetes-version-compatibility",
    ),
    Addon(
        "argo-cd",
        "Argo CD",
        ("argoproj/argocd", "/argocd"),
        "check",
        "https://argo-cd.readthedocs.io/en/stable/operator-manual/installation/#tested-versions",
    ),
    Addon(
        "istio",
        "Istio",
        ("istio/pilot",),
        "check",
        "https://istio.io/latest/docs/releases/supported-releases/#support-status-of-istio-releases",
    ),
    Addon(
        "cilium",
        "Cilium",
        ("cilium/cilium", "cilium/operator"),
        "check",
        "https://docs.cilium.io/en/stable/network/kubernetes/compatibility/",
    ),
    Addon(
        "calico",
        "Calico",
        ("calico/node",),
        "check",
        "https://docs.tigera.io/calico/latest/getting-started/kubernetes/requirements#kubernetes-requirements",
    ),
    Addon(
        "kube-state-metrics",
        "kube-state-metrics",
        ("kube-state-metrics/kube-state-metrics",),
        "check",
        "https://github.com/kubernetes/kube-state-metrics#compatibility-matrix",
    ),
    Addon(
        "keda",
        "KEDA",
        ("kedacore/keda",),
        "check",
        "https://keda.sh/docs/latest/operate/cluster/#kubernetes-compatibility",
    ),
)

# --- Managed Kubernetes: support windows and what staying behind costs ------------------------
SUPPORT_CHECKED = "2026-06"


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
