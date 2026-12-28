"""`kubectl port-forward` commands built from an object's own ports (ADR 0034)."""

from typing import Any

import pytest

from kubeiq.products.manager.forward import MAX_PORTS, port_forward
from kubeiq.products.manager.models import PortForward


def service(*ports: dict[str, Any], **spec: Any) -> PortForward:
    obj = {"spec": {"selector": {"app": "web"}, "ports": list(ports), **spec}}
    found = port_forward("", "services", "shop", "web", obj)
    assert found
    return found


def pod(*ports: dict[str, Any], phase: str = "Running", **spec: Any) -> PortForward:
    obj = {"spec": {"containers": [{"ports": list(ports)}], **spec}, "status": {"phase": phase}}
    found = port_forward("", "pods", "shop", "web-1", obj)
    assert found
    return found


def test_a_service_uses_its_own_ports_and_a_free_unprivileged_local_one() -> None:
    found = service(
        {"port": 80, "name": "http", "targetPort": "web"},
        {"port": 443, "targetPort": 8443},
        {"port": 8080},
        {"port": 3000},  # KubeiQ's own port on this computer
    )
    assert found.note is None
    assert [p.command for p in found.ports] == [
        "kubectl port-forward service/web 8080:80 -n shop",
        "kubectl port-forward service/web 8443:443 -n shop",
        "kubectl port-forward service/web 8081:8080 -n shop",
        "kubectl port-forward service/web 3001:3000 -n shop",
    ]
    assert found.ports[0].name == "http"
    assert all(1024 <= p.local <= 65535 for p in found.ports)


def test_udp_is_left_out_and_said() -> None:
    found = service({"port": 53, "protocol": "UDP"}, {"port": 53, "protocol": "TCP"})
    assert [p.local for p in found.ports] == [8053]
    assert found.note and "TCP" in found.note
    assert pod({"containerPort": 53, "protocol": "UDP"}).ports == []


def test_services_kubectl_cannot_forward_to() -> None:
    assert service({"port": 80}, selector=None).ports == []
    assert service(type="ExternalName", selector=None).note
    # Tried on a cluster: kubectl connects to 8081 on the pod, where nothing listens.
    headless = service({"port": 8081, "targetPort": 80}, {"port": 5432}, clusterIP="None")
    assert [p.port for p in headless.ports] == [5432]
    assert headless.note and "headless" in headless.note


def test_pods_with_sidecars_without_ports_and_not_running() -> None:
    sidecar = {"restartPolicy": "Always", "ports": [{"containerPort": 15000}]}
    setup = {"ports": [{"containerPort": 1}]}
    found = pod({"containerPort": 80}, initContainers=[sidecar, setup])
    assert [p.port for p in found.ports] == [80, 15000]
    assert found.ports[0].command == "kubectl port-forward pod/web-1 8080:80 -n shop"
    [unknown] = pod().ports
    assert unknown.command == "kubectl port-forward pod/web-1 8080:<container-port> -n shop"
    waiting = pod({"containerPort": 80}, phase="Pending")
    assert waiting.ports == [] and waiting.note and "Pending" in waiting.note


def test_workloads() -> None:
    template = {"spec": {"containers": [{"ports": [{"containerPort": 8080}]}]}}
    obj = {"spec": {"replicas": 2, "template": template}}
    found = port_forward("apps", "statefulsets", "shop", "db", obj)
    assert found
    assert found.ports[0].command == "kubectl port-forward statefulset/db 8080:8080 -n shop"
    obj["spec"]["replicas"] = 0
    found = port_forward("apps", "deployments", "shop", "db", obj)
    assert found and found.ports == [] and found.note and "scaled to 0" in found.note


def test_names_are_quoted_and_many_ports_are_capped() -> None:
    obj = {"spec": {"selector": {"a": "b"}, "ports": [{"port": p} for p in range(65500, 65530)]}}
    found = port_forward("", "services", "shop", "a b;id", obj)
    assert found and len(found.ports) == MAX_PORTS and found.note
    assert found.ports[0].command == ("kubectl port-forward 'service/a b;id' 65500:65500 -n shop")


@pytest.mark.parametrize(("group", "resource"), [("", "configmaps"), ("batch", "jobs")])
def test_other_kinds_have_none(group: str, resource: str) -> None:
    assert port_forward(group, resource, "shop", "x", {}) is None
    assert port_forward("", "services", None, "x", {}) is None
