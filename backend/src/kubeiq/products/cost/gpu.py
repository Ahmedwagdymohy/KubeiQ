"""GPUs and the workloads that hold them (ADR 0066). Read-only: KubeiQ shows who holds a GPU,
what that costs and whether it is used, and leaves packing GPUs to the tools built for it.

Kubernetes knows who was given a GPU. Whether the GPU is busy is known only to NVIDIA's DCGM
exporter, so that part appears when the exporter runs in the cluster and KubeiQ may read it.
"""

from datetime import UTC, datetime, timedelta
from typing import Any, Literal

from kubernetes.client import ApiClient
from kubernetes.client.exceptions import ApiException
from pydantic import BaseModel

from kubeiq.core import k8s
from kubeiq.core.times import UtcDatetime
from kubeiq.products.cost import opencost
from kubeiq.products.cost.allocate import Pod, Priced, is_gpu
from kubeiq.products.cost.prices import HOURS_PER_MONTH, Basis
from kubeiq.usage.quantity import parse

DCGM_PORT = 9400
DCGM_APPS = ("nvidia-dcgm-exporter", "dcgm-exporter")
MAX_EXPORTERS = 30  # one per GPU node; more are not read
UTIL, MEMORY_USED = "DCGM_FI_DEV_GPU_UTIL", "DCGM_FI_DEV_FB_USED"
IDLE_PERCENT = 5.0
IDLE_AFTER_HOURS = 1.0  # a pod that just started is loading, not idle
IDLE_FOR = timedelta(minutes=30)  # under IDLE_PERCENT at every reading for this long
NOTEBOOK_AFTER_HOURS = 24.0
KUEUE = "/apis/kueue.x-k8s.io/v1beta1/workloads"
MAX_WAITING = 50

Role = Literal["notebook", "model_server", "training", "other"]
Sharing = Literal["whole", "time_sliced", "mig"]
Flag = Literal["idle", "notebook", "pending", "oom"]

_NOTEBOOK = ("jupyter", "notebook", "rstudio", "code-server", "vscode")
_SERVER = (
    "vllm",
    "triton",
    "text-generation-inference",
    "tgi",
    "ollama",
    "kserve",
    "torchserve",
    "tensorflow/serving",
    "llama",
    "nvcr.io/nim",
)
_TRAINING_KINDS = ("Job", "CronJob", "PyTorchJob", "TFJob", "MPIJob", "RayJob", "JobSet")
_MODEL_LABELS = (
    "nvidia.com/gpu.product",
    "cloud.google.com/gke-accelerator",
    "karpenter.k8s.aws/instance-gpu-name",
    "kubernetes.azure.com/accelerator",
)


class GpuNode(BaseModel):
    name: str
    instance: str | None
    model: str | None
    sharing: Sharing
    gpus: float  # as the node offers them: with time-slicing, the slices
    requested: float
    monthly: float  # the GPU part of the node's price
    unallocated_monthly: float
    basis: Basis


class Reading(BaseModel):
    """What DCGM says about the GPUs of one workload, at this moment."""

    percent: float  # average over its GPUs
    memory_gb: float


class GpuWorkload(BaseModel):
    namespace: str
    kind: str
    name: str
    role: Role
    gpus: float
    pods: int
    monthly: float  # for its GPUs only
    since: UtcDatetime | None  # its oldest pod that holds a GPU
    reading: Reading | None
    flags: list[Flag]


class Waiting(BaseModel):
    """A pod or a queued job that wants a GPU and has none yet."""

    namespace: str
    name: str
    queue: str | None
    gpus: float
    reason: str
    since: UtcDatetime | None


class Dcgm(BaseModel):
    # "found": exporter pods exist and no admin has confirmed their namespace, so none is read.
    state: Literal["none", "found", "read", "forbidden", "error"] = "none"
    namespace: str | None = None  # the one an admin confirmed
    suggested: list[str] = []  # namespaces with pods that look like the exporter
    exporters: int = 0
    grant: str | None = None


class GpuReport(BaseModel):
    cluster_id: str
    currency: str
    gpus: float
    requested: float
    monthly: float
    unallocated_monthly: float
    idle_monthly: float  # held by workloads flagged idle
    nodes: list[GpuNode]
    workloads: list[GpuWorkload]
    waiting: list[Waiting]
    dcgm: Dcgm
    kueue: bool


def _sharing(labels: dict[str, str], capacity: dict[str, Any]) -> Sharing:
    if any(key.startswith("nvidia.com/mig-") for key in capacity):
        return "mig"
    if labels.get("nvidia.com/mig.config.state") == "success" and labels.get(
        "nvidia.com/mig.strategy"
    ) not in (None, "none"):
        return "mig"
    try:
        sliced = int(labels.get("nvidia.com/gpu.replicas") or 1) > 1
    except ValueError:
        sliced = False
    if sliced or labels.get("nvidia.com/gpu.sharing-strategy") == "time-slicing":
        return "time_sliced"
    return "whole"


def _model(labels: dict[str, str]) -> str | None:
    return next((labels[key] for key in _MODEL_LABELS if labels.get(key)), None)


def role_of(pod: Pod) -> Role:
    said = " ".join(f"{c.image} {c.command}" for c in pod.containers).lower()
    said += f" {pod.workload.name.lower()}"
    if pod.workload.kind == "Notebook" or any(word in said for word in _NOTEBOOK):
        return "notebook"
    if pod.workload.kind in ("InferenceService", "LLMInferenceService") or any(
        word in said for word in _SERVER
    ):
        return "model_server"
    if pod.workload.kind in _TRAINING_KINDS:
        return "training"
    return "other"


def _at(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


USUAL_NAMESPACES = ("gpu-operator", "nvidia-gpu-operator")
MAX_SUGGESTED = 5


def _looks_like_exporter(pod: Pod) -> bool:
    return pod.phase == "Running" and (
        pod.labels.get("app") in DCGM_APPS or pod.labels.get("app.kubernetes.io/name") in DCGM_APPS
    )


def suggested(priced: Priced) -> list[str]:
    """Namespaces with pods that look like the exporter, the usual ones first."""
    found = {p.namespace for p in priced.pods if _looks_like_exporter(p)}
    return sorted(found, key=lambda n: (n not in USUAL_NAMESPACES, n))[:MAX_SUGGESTED]


def exporters(priced: Priced, namespace: str) -> list[Pod]:
    """The exporter's pods in the namespace an admin confirmed, and nowhere else."""
    return [p for p in priced.pods if p.namespace == namespace and _looks_like_exporter(p)][
        :MAX_EXPORTERS
    ]


def grant(namespace: str) -> str:
    """The command that lets KubeiQ read the exporter's pods. Wider than the one for OpenCost:
    the exporter is one pod per node with changing names, so it covers the namespace's pods."""
    return (
        f"kubectl -n {namespace} create role kubeiq-dcgm --verb=get --resource=pods/proxy && "
        f"kubectl -n {namespace} create rolebinding kubeiq-dcgm "
        "--role=kubeiq-dcgm --serviceaccount=kubeiq:kubeiq"
    )


def read_dcgm(
    api: ApiClient, priced: Priced, namespace: str | None
) -> tuple[Dcgm, dict[tuple[str, str], Reading]]:
    """Use and memory per (namespace, pod), from every exporter in the confirmed namespace.
    Never raises, and one exporter that refuses or is silent does not stop the others."""
    seen = suggested(priced)
    if namespace is None:
        return Dcgm(state="found" if seen else "none", suggested=seen), {}
    found = exporters(priced, namespace)
    status = Dcgm(state="read", namespace=namespace, suggested=seen, exporters=len(found))
    if not found:
        status.state = "error"
        return status, {}
    use: dict[tuple[str, str], list[float]] = {}
    memory: dict[tuple[str, str], float] = {}
    answered = refused = 0
    for exporter in found:
        where = f"/api/v1/namespaces/{exporter.namespace}/pods/{exporter.name}:{DCGM_PORT}"
        try:
            text = opencost.page(api, f"{where}/proxy/metrics")
        except ApiException as exc:
            refused += exc.status in (401, 403)
            continue
        except opencost.READ_ERRORS:
            continue  # this exporter did not answer; the others may
        answered += 1
        for metric, labels, value in opencost.samples(text, (UTIL, MEMORY_USED)):
            key = (
                labels.get("namespace") or labels.get("exported_namespace") or "",
                labels.get("pod") or labels.get("exported_pod") or "",
            )
            if not key[1]:
                continue  # a GPU nobody holds
            if metric == UTIL and 0 <= value <= 100:
                use.setdefault(key, []).append(value)
            elif metric == MEMORY_USED and value >= 0:
                memory[key] = memory.get(key, 0.0) + value / 1024  # MiB
    if not answered:
        status.state = "forbidden" if refused else "error"
        status.grant = grant(namespace) if refused else None
        return status, {}
    return status, {
        key: Reading(percent=sum(values) / len(values), memory_gb=memory.get(key, 0.0))
        for key, values in use.items()
    }


def read_kueue(api: ApiClient) -> tuple[bool, list[Waiting]]:
    """Jobs Kueue has not admitted yet, with its reason. (False, []) without Kueue."""
    try:
        items = k8s.get_json(api, KUEUE, [("limit", "500")]).get("items") or []
    except Exception:
        return False, []
    waiting: list[Waiting] = []
    for item in items:
        meta, spec = item.get("metadata") or {}, item.get("spec") or {}
        conditions = {c.get("type"): c for c in (item.get("status") or {}).get("conditions") or []}
        if (conditions.get("Admitted") or {}).get("status") == "True" or conditions.get(
            "Finished", {}
        ).get("status") == "True":
            continue
        gpus = 0.0
        for group in spec.get("podSets") or []:
            pod_spec = ((group.get("template") or {}).get("spec")) or {}
            for c in pod_spec.get("containers") or []:
                asked = (c.get("resources") or {}).get("requests") or {}
                gpus += int(group.get("count") or 1) * sum(
                    parse(v) for k, v in asked.items() if is_gpu(k)
                )
        if gpus <= 0:
            continue
        why = conditions.get("QuotaReserved") or {}
        waiting.append(
            Waiting(
                namespace=str(meta.get("namespace") or ""),
                name=str(meta.get("name") or ""),
                queue=spec.get("queueName"),
                gpus=gpus,
                reason=str(why.get("message") or "Waiting in the queue")[:300],
                since=_at(meta.get("creationTimestamp")),
            )
        )
    return True, waiting[:MAX_WAITING]


def _unscheduled(priced: Priced) -> list[Waiting]:
    """Pods that asked for a GPU and are on no node, with what the scheduler said."""
    said: dict[tuple[str, str], str] = {}
    for raw in priced.snapshot.of("pods"):
        meta = raw.get("metadata") or {}
        for c in (raw.get("status") or {}).get("conditions") or []:
            if c.get("type") == "PodScheduled" and c.get("status") == "False":
                key = (str(meta.get("namespace")), str(meta.get("name")))
                said[key] = str(c.get("message") or "")
    return [
        Waiting(
            namespace=p.namespace,
            name=p.name,
            queue=None,
            gpus=p.gpus,
            reason=(said.get((p.namespace, p.name)) or "Not on a node yet")[:300],
            since=_at(p.created),
        )
        for p in priced.pods
        if p.gpus > 0 and p.phase == "Pending" and not p.node
    ]


def report(
    cluster_id: str,
    priced: Priced,
    dcgm: Dcgm,
    readings: dict[tuple[str, str], Reading],
    kueue: tuple[bool, list[Waiting]],
    now: datetime | None = None,
    quiet_since: dict[tuple[str, str], datetime] | None = None,
) -> GpuReport:
    """``quiet_since``: per (namespace, pod), since when every reading of it was under
    ``IDLE_PERCENT``. One low reading is not "idle": a model between two requests looks the same.
    """
    now = now or datetime.now(UTC)
    held: dict[str, float] = {}
    for pod in priced.pods:
        if pod.gpus > 0 and pod.node:
            held[pod.node] = held.get(pod.node, 0.0) + pod.gpus
    raw_nodes = {n["metadata"]["name"]: n for n in priced.snapshot.of("nodes")}
    nodes = []
    for node in priced.nodes:
        if node.gpus <= 0:
            continue
        capacity = (raw_nodes.get(node.name, {}).get("status") or {}).get("capacity") or {}
        requested = min(held.get(node.name, 0.0), node.gpus)
        nodes.append(
            GpuNode(
                name=node.name,
                instance=node.rates.instance,
                model=_model(node.labels),
                sharing=_sharing(node.labels, capacity),
                gpus=node.gpus,
                requested=requested,
                monthly=node.gpus * node.rates.gpu_hour * HOURS_PER_MONTH,
                unallocated_monthly=(node.gpus - requested) * node.rates.gpu_hour * HOURS_PER_MONTH,
                basis=node.rates.basis,
            )
        )

    groups: dict[tuple[str, str, str], list[Pod]] = {}
    for pod in priced.pods:
        if pod.gpus > 0:
            key = (pod.namespace, pod.workload.kind, pod.workload.name)
            groups.setdefault(key, []).append(pod)
    workloads = []
    for (namespace, kind, name), pods in groups.items():
        running = [p for p in pods if p.node and p.phase == "Running"]
        started = [at for p in running if (at := _at(p.created))]
        since = min(started) if started else None
        hours = (now - since).total_seconds() / 3600 if since else 0.0
        seen = [r for p in running if (r := readings.get((p.namespace, p.name)))]
        reading = (
            Reading(
                percent=sum(r.percent for r in seen) / len(seen),
                memory_gb=sum(r.memory_gb for r in seen),
            )
            if seen
            else None
        )
        role = role_of(pods[0])
        flags: list[Flag] = []
        quiet = [(quiet_since or {}).get((p.namespace, p.name)) for p in running]
        stayed = bool(quiet) and all(q is not None and now - q >= IDLE_FOR for q in quiet)
        if reading and reading.percent < IDLE_PERCENT and hours >= IDLE_AFTER_HOURS and stayed:
            flags.append("idle")
        if role == "notebook" and hours >= NOTEBOOK_AFTER_HOURS:
            flags.append("notebook")
        if any(p.phase == "Pending" for p in pods):
            flags.append("pending")
        if any(c.oom_killed for p in pods for c in p.containers):
            flags.append("oom")
        workloads.append(
            GpuWorkload(
                namespace=namespace,
                kind=kind,
                name=name,
                role=role,
                gpus=sum(p.gpus for p in pods),
                pods=len(pods),
                monthly=sum(p.gpu_cost for p in pods) * HOURS_PER_MONTH,
                since=since,
                reading=reading,
                flags=flags,
            )
        )
    workloads.sort(key=lambda w: (-w.monthly, w.namespace, w.name))
    queued_here, queued = kueue
    return GpuReport(
        cluster_id=cluster_id,
        currency=priced.currency,
        gpus=sum(n.gpus for n in nodes),
        requested=sum(n.requested for n in nodes),
        monthly=sum(n.monthly for n in nodes),
        unallocated_monthly=sum(n.unallocated_monthly for n in nodes),
        idle_monthly=sum(w.monthly for w in workloads if "idle" in w.flags),
        nodes=sorted(nodes, key=lambda n: (-n.unallocated_monthly, n.name)),
        workloads=workloads,
        waiting=[*_unscheduled(priced), *queued][:MAX_WAITING],
        dcgm=dcgm,
        kueue=queued_here,
    )
