"""Reading an OpenCost that already runs in the cluster (ADR 0061). Detected, never required.

OpenCost knows what the nodes and disks really cost: it reads the cloud's price list with the
account's own terms, and its operator may have given it custom prices. KubeiQ takes those prices
and does its own sums with them, so every page stays one model.

The prices come from OpenCost's metrics page (``/metrics``), the interface it has kept stable
longest. It is read through the API server's service proxy with KubeiQ's own account, so nothing is
exposed and no address is configured.
"""

import re
from dataclasses import dataclass, field
from typing import Any

from kubernetes.client import ApiClient
from kubernetes.client.exceptions import ApiException
from pydantic import BaseModel

from kubeiq.core.k8s import REQUEST_TIMEOUT

MAX_BYTES = 8 * 2**20  # the metrics page of a very large cluster; more is not read
NAMES = ("opencost", "kubecost-cost-analyzer", "cost-analyzer")
PORTS = (9003,)  # OpenCost's API and metrics port, also inside Kubecost's cost-analyzer
_LINE = re.compile(r"^([a-zA-Z_:][a-zA-Z0-9_:]*)(?:\{(.*)\})?\s+(\S+)(?:\s+\d+)?$")
_LABEL = re.compile(r'([a-zA-Z_][a-zA-Z0-9_]*)="((?:[^"\\]|\\.)*)"')


class Where(BaseModel):
    namespace: str
    name: str
    port: int


class Status(BaseModel):
    """What the page says about OpenCost in this cluster."""

    found: bool = False
    used: bool = False
    namespace: str | None = None
    name: str | None = None
    nodes: int = 0  # nodes it gave a price for
    error: str | None = None  # found, and KubeiQ could not read it
    grant: str | None = None  # the command that lets KubeiQ read it


@dataclass(frozen=True)
class NodePrice:
    """One node, per hour, in OpenCost's currency."""

    hourly: float
    cpu_core_hour: float
    memory_gb_hour: float
    gpu_hour: float


@dataclass
class Known:
    nodes: dict[str, NodePrice] = field(default_factory=dict)
    volume_gb_hour: dict[str, float] = field(default_factory=dict)  # by PersistentVolume name


def find(services: list[dict[str, Any]]) -> Where | None:
    """The OpenCost service among the cluster's services, if there is one."""
    for item in services:
        meta, spec = item.get("metadata") or {}, item.get("spec") or {}
        labels: dict[str, str] = meta.get("labels") or {}
        name = str(meta.get("name") or "")
        known = labels.get("app.kubernetes.io/name") in NAMES or labels.get("app") in NAMES
        if not known and name not in NAMES:
            continue
        for port in spec.get("ports") or []:
            if port.get("port") in PORTS:
                return Where(namespace=str(meta.get("namespace")), name=name, port=port["port"])
    return None


def page(api: ApiClient, path: str) -> str:
    """A metrics page as text, read through the API server with KubeiQ's own account."""
    method, url, headers, _, _ = api.param_serialize(
        method="GET",
        resource_path=path,
        header_params={"Accept": "text/plain"},
        auth_settings=["BearerToken"],
    )
    response: Any = api.call_api(
        method, url, header_params=headers, _request_timeout=REQUEST_TIMEOUT
    )
    data: bytes = response.read(MAX_BYTES) or b""
    if not 200 <= response.status < 300:
        raise ApiException(status=response.status, reason=response.reason)
    return data.decode(errors="replace")


def fetch(api: ApiClient, where: Where) -> str:
    """OpenCost's metrics page as text, through the API server."""
    return page(
        api,
        f"/api/v1/namespaces/{where.namespace}/services/{where.name}:{where.port}/proxy/metrics",
    )


def samples(text: str, wanted: tuple[str, ...]) -> list[tuple[str, dict[str, str], float]]:
    """(metric, labels, value) of the lines whose metric is wanted. The rest is skipped, and so
    is anything that is not a finite number."""
    found: list[tuple[str, dict[str, str], float]] = []
    for line in text.splitlines():
        if not line or line[0] == "#" or not line.startswith(wanted):
            continue
        match = _LINE.match(line.strip())
        if not match or match.group(1) not in wanted:
            continue
        try:
            value = float(match[3])
        except ValueError:
            continue
        if value == value and abs(value) != float("inf"):
            found.append((match.group(1), dict(_LABEL.findall(match.group(2) or "")), value))
    return found


def parse(text: str) -> Known:
    """The hourly prices in a metrics page. Lines that are not prices are skipped, and so is
    anything that does not read as a sane number."""
    known = Known()
    parts: dict[str, dict[str, float]] = {}
    for line in text.splitlines():
        if not line or line[0] == "#" or "_hourly_cost" not in line:
            continue
        match = _LINE.match(line.strip())
        if not match:
            continue
        metric, labels, raw = match.group(1), dict(_LABEL.findall(match.group(2) or "")), match[3]
        try:
            value = float(raw)
        except ValueError:
            continue
        if not 0 <= value < 100_000:  # NaN fails this too
            continue
        if metric == "pv_hourly_cost":
            name = labels.get("persistentvolume") or labels.get("volumename")
            if name:
                known.volume_gb_hour[name] = value
        elif metric.startswith("node_") and labels.get("node"):
            parts.setdefault(labels["node"], {})[metric] = value
    for node, found in parts.items():
        total = found.get("node_total_hourly_cost")
        if total is None or total <= 0:
            continue
        known.nodes[node] = NodePrice(
            hourly=total,
            cpu_core_hour=found.get("node_cpu_hourly_cost", 0.0),
            memory_gb_hour=found.get("node_ram_hourly_cost", 0.0),
            gpu_hour=found.get("node_gpu_hourly_cost", 0.0),
        )
    return known


def grant(where: Where) -> str:
    """The command that lets KubeiQ's account read this one service's pages, and nothing else."""
    target = f"{where.name}:{where.port}"
    return (
        f"kubectl -n {where.namespace} create role kubeiq-opencost --verb=get "
        f"--resource=services/proxy --resource-name={target} && "
        f"kubectl -n {where.namespace} create rolebinding kubeiq-opencost "
        "--role=kubeiq-opencost --serviceaccount=kubeiq:kubeiq"
    )


def read(api: ApiClient, services: list[dict[str, Any]], use: bool) -> tuple[Status, Known | None]:
    """Look for OpenCost and read its prices. Never raises: a cluster without OpenCost, or with
    one KubeiQ cannot read, is priced by KubeiQ's own table and the page says why."""
    where = find(services)
    if where is None:
        return Status(), None
    status = Status(found=True, namespace=where.namespace, name=where.name)
    if not use:
        return status, None
    try:
        known = parse(fetch(api, where))
    except ApiException as exc:
        if exc.status in (401, 403):
            status.error = "KubeiQ's account may not read it"
            status.grant = grant(where)
        else:
            status.error = f"It did not answer ({exc.status or 'no reply'})"
        return status, None
    except Exception:
        status.error = "It did not answer"
        return status, None
    if not known.nodes:
        status.error = "It has no node prices yet"
        return status, None
    status.used, status.nodes = True, len(known.nodes)
    return status, known
