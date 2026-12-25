"""`kubectl port-forward` commands from an object's own ports.

KubeiQ does not forward anything itself: an app served through KubeiQ's address would run with the
session of whoever opens it (ADR 0034).
"""

from typing import Any

from kubeiq.detectors import commands
from kubeiq.products.manager.models import ForwardedPort, PortForward

# As kubectl names them. It picks one running pod of a workload or Service.
_TARGETS = {
    ("", "pods"): "pod",
    ("", "services"): "service",
    ("apps", "deployments"): "deployment",
    ("apps", "statefulsets"): "statefulset",
    ("apps", "daemonsets"): "daemonset",
    ("apps", "replicasets"): "replicaset",
}
MAX_PORTS = 20
_OWN_PORT = 3000  # KubeiQ's own, on the computer of whoever runs it there


def port_forward(
    group: str, resource: str, namespace: str | None, name: str, obj: dict[str, Any]
) -> PortForward | None:
    kind = _TARGETS.get((group, resource))
    if not kind or not namespace:
        return None
    spec = obj.get("spec") or {}
    if kind == "service":
        ports, note = _service(spec)
    else:
        ports, note = _pods(kind, spec, obj.get("status") or {})
    if note and not ports:
        return PortForward(note=note)
    target = f"{kind}/{name}"
    if not ports:
        placeholder = commands.placeholder("container port")
        command = commands.port_forward(target, 8080, placeholder, namespace)
        return PortForward(
            ports=[ForwardedPort(port=None, local=8080, command=command)],
            note="It does not say which port it listens on. Put that port in the command",
        )
    if len(ports) > MAX_PORTS:
        note = f"The first {MAX_PORTS} of {len(ports)} ports"
    taken = {_OWN_PORT}
    forwarded = []
    for port, port_name in list(ports.items())[:MAX_PORTS]:
        local = _local(port, taken)
        taken.add(local)
        command = commands.port_forward(target, local, port, namespace)
        forwarded.append(ForwardedPort(port=port, name=port_name, local=local, command=command))
    return PortForward(ports=forwarded, note=note)


def _local(port: int, taken: set[int]) -> int:
    """The same port, or 80 as 8080 and 443 as 8443: ports below 1024 need an administrator."""
    local = port if port >= 1024 else port + 8000
    while local in taken:
        local = local + 1 if local < 65535 else 8000
    return local


Ports = dict[int, str | None]  # number -> name


def _tcp(items: list[dict[str, Any]], key: str) -> Ports:
    found: Ports = {}
    for item in items:
        if item.get(key) and item.get("protocol", "TCP") == "TCP":
            found.setdefault(int(item[key]), item.get("name") or None)
    return found


_NOT_TCP = "kubectl forwards TCP ports only"


def _service(spec: dict[str, Any]) -> tuple[Ports, str | None]:
    if not spec.get("selector"):
        return {}, "This Service selects no pods itself, so kubectl cannot forward to it"
    items = spec.get("ports") or []
    ports = _tcp(items, "port")
    if spec.get("clusterIP") == "None":
        # kubectl ignores targetPort here and connects to the Service's port on the pod.
        same = {p["port"] for p in items if p.get("targetPort") in (None, p["port"])}
        kept = {p: n for p, n in ports.items() if p in same}
        if len(kept) < len(ports):
            return kept, (
                "This Service is headless, and kubectl cannot follow its target ports. Forward to "
                "one of its pods instead"
            )
    if len(ports) < len({(p.get("port"), p.get("protocol", "TCP")) for p in items}):
        return ports, _NOT_TCP
    return ports, None


def _pods(kind: str, spec: dict[str, Any], status: dict[str, Any]) -> tuple[Ports, str | None]:
    if kind == "pod":
        if (phase := status.get("phase")) != "Running":
            return {}, f"This needs a running pod, and this one is {phase or 'not running'}"
        pod = spec
    else:
        if spec.get("replicas") == 0:
            return {}, "This is scaled to 0, so there is no pod to forward to"
        pod = (spec.get("template") or {}).get("spec") or {}
    sidecars = [c for c in pod.get("initContainers") or [] if c.get("restartPolicy") == "Always"]
    items = [p for c in [*(pod.get("containers") or []), *sidecars] for p in c.get("ports") or []]
    ports = _tcp(items, "containerPort")
    return ports, _NOT_TCP if items and not ports else None
