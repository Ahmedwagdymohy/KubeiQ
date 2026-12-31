"""Cluster Cost reading an OpenCost that runs in the cluster (ADR 0061)."""

from typing import Any

import pytest
from fastapi.testclient import TestClient
from kubernetes.client.exceptions import ApiException

from kubeiq.products.cost import opencost, service
from kubeiq.products.cost.allocate import price
from kubeiq.products.cost.prices import PriceSheet
from tests.fake_cost import TABLE, Cluster, read, shop
from tests.fake_cost import cost_cluster as cost_cluster
from tests.test_api_tokens import CLUSTER, member, sign_in

SERVICE: dict[str, Any] = {
    "metadata": {
        "name": "opencost",
        "namespace": "opencost",
        "labels": {"app.kubernetes.io/name": "opencost"},
    },
    "spec": {"ports": [{"name": "http", "port": 9003}, {"name": "ui", "port": 9090}]},
}
PAGE = """\
# HELP node_total_hourly_cost node_total_hourly_cost Total node cost per hour
# TYPE node_total_hourly_cost gauge
node_total_hourly_cost{instance="node-a",instance_type="m5.xlarge",node="node-a",region="eu"} 0.1
node_cpu_hourly_cost{instance="node-a",node="node-a"} 0.015
node_ram_hourly_cost{instance="node-a",node="node-a"} 0.0025
node_gpu_hourly_cost{instance="node-a",node="node-a"} 0
node_total_hourly_cost{node="gone"} NaN
node_total_hourly_cost{node="odd"} -4
pv_hourly_cost{persistentvolume="pv-db",provider_id="vol-1",volumename="pv-db"} 0.0001 1767180000000
kubecost_cluster_management_cost{provisioner_name="EKS"} 0.1
go_goroutines 61
this line is not a metric
"""


def test_the_service_is_found_by_name_or_label() -> None:
    assert opencost.find([SERVICE]) == opencost.Where(
        namespace="opencost", name="opencost", port=9003
    )
    kubecost = {
        "metadata": {"name": "kc", "namespace": "kubecost", "labels": {"app": "cost-analyzer"}},
        "spec": {"ports": [{"port": 9090}, {"port": 9003}]},
    }
    assert opencost.find([kubecost]) == opencost.Where(namespace="kubecost", name="kc", port=9003)
    other = {"metadata": {"name": "web", "namespace": "shop"}, "spec": {"ports": [{"port": 9003}]}}
    no_port = {
        "metadata": {"name": "opencost", "namespace": "x"},
        "spec": {"ports": [{"port": 80}]},
    }
    assert opencost.find([other, no_port]) is None


def test_prices_are_read_from_the_metrics_page() -> None:
    known = opencost.parse(PAGE)
    assert set(known.nodes) == {"node-a"}  # NaN and negative prices are not prices
    assert known.nodes["node-a"] == opencost.NodePrice(0.1, 0.015, 0.0025, 0.0)
    assert known.volume_gb_hour == {"pv-db": 0.0001}
    assert opencost.parse("").nodes == {} and opencost.parse("garbage{{{ 1").nodes == {}


def test_a_node_opencost_knows_is_priced_by_it() -> None:
    cluster = shop()
    known = opencost.parse(PAGE)
    found = price(read(cluster), TABLE, PriceSheet(usd_rate=2, discount=50), known)
    node = found.nodes[0]
    # Converted to the sheet's currency. The sheet's discount is for list prices, not these.
    assert node.rates.basis == "opencost" and node.rates.hourly == pytest.approx(0.2)
    assert node.rates.cpu_core_hour == pytest.approx(0.03)
    assert node.rates.memory_gb_hour == pytest.approx(0.005)
    assert all(p.basis == "opencost" for p in found.pods if p.node == "node-a")
    # The admin's own price for the instance type still wins.
    own = price(read(cluster), TABLE, PriceSheet(instances={"m5.xlarge": 0.5}), known)
    assert own.nodes[0].rates.basis == "custom" and own.nodes[0].rates.hourly == 0.5
    # A node it has no price for falls back to the table.
    table = price(read(cluster), TABLE, PriceSheet(), opencost.Known())
    assert table.nodes[0].rates.basis == "list"


def test_a_total_without_a_split_is_split_like_any_node() -> None:
    known = opencost.parse('node_total_hourly_cost{node="node-a"} 0.1\n')
    found = price(read(shop()), TABLE, PriceSheet(), known)
    rates, node = found.nodes[0].rates, found.nodes[0]
    assert rates.basis == "opencost" and rates.hourly == pytest.approx(0.1)
    split = node.cores * rates.cpu_core_hour + node.memory / 2**30 * rates.memory_gb_hour
    assert split == pytest.approx(0.1)


def test_reading_never_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    assert opencost.read(None, [], True) == (opencost.Status(), None)  # type: ignore[arg-type]

    def refused(*_: Any) -> str:
        raise ApiException(status=403, reason="Forbidden")

    monkeypatch.setattr(opencost, "fetch", refused)
    status, known = opencost.read(None, [SERVICE], True)  # type: ignore[arg-type]
    assert known is None and status.found and not status.used
    assert status.error == "KubeiQ's account may not read it"
    assert status.grant and "--resource-name=opencost:9003" in status.grant
    assert "-n opencost" in status.grant and "--verb=get" in status.grant

    def broken(*_: Any) -> str:
        raise OSError("connection reset")

    monkeypatch.setattr(opencost, "fetch", broken)
    status, known = opencost.read(None, [SERVICE], True)  # type: ignore[arg-type]
    assert known is None and status.error == "It did not answer" and status.grant is None

    monkeypatch.setattr(opencost, "fetch", lambda *_: "go_goroutines 3\n")
    status, _ = opencost.read(None, [SERVICE], True)  # type: ignore[arg-type]
    assert status.error == "It has no node prices yet"

    monkeypatch.setattr(opencost, "fetch", lambda *_: PAGE)
    status, known = opencost.read(None, [SERVICE], True)  # type: ignore[arg-type]
    assert status.used and status.nodes == 1 and known is not None and status.error is None
    # Turned off under Prices: found, and left alone.
    status, known = opencost.read(None, [SERVICE], False)  # type: ignore[arg-type]
    assert status.found and not status.used and known is None and status.error is None


def test_the_report_says_where_its_prices_come_from(
    client: TestClient, cost_cluster: Cluster, monkeypatch: pytest.MonkeyPatch
) -> None:
    member(client, "dev", [])
    params = {"cluster_id": CLUSTER}
    body = client.get("/api/v1/cost/report", params=params).json()
    assert body.get("source") == "kubeiq", body
    assert body["opencost"]["found"] is False

    cost_cluster.put("services", *cost_cluster.answers["/api/v1/services"], SERVICE)
    monkeypatch.setattr(opencost, "fetch", lambda *_: PAGE)
    service.forget_cache()
    body = client.get("/api/v1/cost/report", params=params).json()
    assert body["source"] == "opencost" and body["opencost"]["used"]
    nodes = {n["name"]: n for n in body["nodes"]}
    assert nodes["node-a"]["basis"] == "opencost"
    assert nodes["node-a"]["monthly"] == pytest.approx(0.1 * 730)
    assert body["accuracy"].get("opencost", 0) > 0
    assert {n["basis"] for n in body["nodes"]} == {"opencost", "list"}  # one it has no price for

    # The command that grants access is for admins.
    cost_cluster_error = ApiException(status=403, reason="Forbidden")

    def refused(*_: Any) -> str:
        raise cost_cluster_error

    monkeypatch.setattr(opencost, "fetch", refused)
    service.forget_cache()
    body = client.get("/api/v1/cost/report", params=params).json()
    assert body["source"] == "kubeiq" and body["opencost"]["grant"].startswith(
        "kubectl -n opencost"
    )
    assert {n["basis"] for n in body["nodes"]} == {"list"}
    dev = sign_in(client, "dev", "dev-password").get("/api/v1/cost/report", params=params).json()
    assert dev["opencost"]["error"] and dev["opencost"]["grant"] is None
    monkeypatch.setattr(opencost, "fetch", lambda *_: PAGE)

    sheet = client.get("/api/v1/cost/prices").json()["sheet"]
    assert sheet["opencost"] is True
    client.put("/api/v1/cost/prices", json={**sheet, "opencost": False})
    body = client.get("/api/v1/cost/report", params=params).json()
    assert body["source"] == "kubeiq" and body["opencost"] == {
        "found": True,
        "used": False,
        "namespace": "opencost",
        "name": "opencost",
        "nodes": 0,
        "error": None,
        "grant": None,
    }
