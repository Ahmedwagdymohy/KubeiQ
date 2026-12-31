"""Cluster Cost reading an OpenCost that runs in the cluster (ADR 0061)."""

import io
from typing import Any

import pytest
import urllib3
from fastapi.testclient import TestClient
from kubernetes.client import rest
from kubernetes.client.exceptions import ApiException
from loguru import logger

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


WHERE = opencost.Where(namespace="opencost", name="opencost", port=9003)


class Api:
    """An API client that answers like the real one: a ``RESTResponse`` around a urllib3
    response that was not read yet."""

    def __init__(self, body: bytes = PAGE.encode(), status: int = 200) -> None:
        self.body, self.status, self.paths = body, status, []  # type: ignore[var-annotated]

    def param_serialize(self, **kw: Any) -> tuple[Any, ...]:
        self.paths.append(kw["resource_path"])
        return "GET", "http://cluster" + kw["resource_path"], {}, None, None

    def call_api(self, *_: Any, **__: Any) -> rest.RESTResponse:
        raw = urllib3.HTTPResponse(
            body=io.BytesIO(self.body), preload_content=False, status=self.status
        )
        return rest.RESTResponse(raw)


def confirm(client: TestClient, **what: Any) -> Any:
    return client.put("/api/v1/cost/sources", json={"cluster_id": CLUSTER, **what})


def test_services_that_look_like_opencost_are_suggested() -> None:
    kubecost = {
        "metadata": {"name": "kc", "namespace": "kubecost", "labels": {"app": "cost-analyzer"}},
        "spec": {"ports": [{"port": 9090}, {"port": 9003}]},
    }
    posing = {**SERVICE, "metadata": {**SERVICE["metadata"], "namespace": "anyones"}}
    other = {"metadata": {"name": "web", "namespace": "shop"}, "spec": {"ports": [{"port": 9003}]}}
    no_port = {
        "metadata": {"name": "opencost", "namespace": "x"},
        "spec": {"ports": [{"port": 80}]},
    }
    found = opencost.candidates([posing, other, kubecost, no_port, SERVICE])
    # The namespaces an install by the book uses come first. All are only suggestions.
    assert found == [
        opencost.Where(namespace="kubecost", name="kc", port=9003),
        WHERE,
        opencost.Where(namespace="anyones", name="opencost", port=9003),
    ]


def test_a_page_is_read_through_the_real_client_with_a_limit() -> None:
    """The client's ``RESTResponse.read()`` takes no size: the body is read from the connection
    underneath, at most as many bytes as asked for."""
    assert opencost.page(Api(), "/x") == PAGE  # type: ignore[arg-type]
    cut = opencost.page(Api(b"a 1\nb 2\nc 3"), "/x", most=6)  # type: ignore[arg-type]
    assert cut == "a 1\n"  # the half line at the cut is dropped, not read as a number
    with pytest.raises(ApiException) as refused:
        opencost.page(Api(b"no", 403), "/x")  # type: ignore[arg-type]
    assert refused.value.status == 403


def test_only_the_confirmed_service_is_read() -> None:
    """Anyone who may create a Service could pose as OpenCost and set every price. Nothing is
    read until an admin confirms a namespace and a name."""
    posing = {**SERVICE, "metadata": {**SERVICE["metadata"], "namespace": "evil"}}
    api = Api()
    status, known = opencost.read(api, [posing], None)  # type: ignore[arg-type]
    assert known is None and not status.found and not status.used and api.paths == []
    assert status.suggested == [opencost.Where(namespace="evil", name="opencost", port=9003)]
    # Confirmed elsewhere: the one in "evil" is still not read.
    status, known = opencost.read(api, [posing], WHERE)  # type: ignore[arg-type]
    assert known is None and api.paths == []
    assert status.error == "The Service an admin confirmed is no longer there"
    # Through the real client, all the way to prices.
    status, known = opencost.read(api, [posing, SERVICE], WHERE)  # type: ignore[arg-type]
    assert status.used and known is not None and set(known.nodes) == {"node-a"}
    assert api.paths == ["/api/v1/namespaces/opencost/services/opencost:9003/proxy/metrics"]


def test_a_confirmed_service_is_a_name_not_a_path() -> None:
    for bad in ("../../nodes", "a/b", "Open Cost", ""):
        with pytest.raises(ValueError):
            opencost.Where(namespace=bad, name="opencost", port=9003)
        with pytest.raises(ValueError):
            opencost.Where(namespace="opencost", name=bad, port=9003)
    with pytest.raises(ValueError):
        opencost.Where(namespace="opencost", name="opencost", port=0)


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
    assert opencost.read(None, [], None) == (opencost.Status(), None)  # type: ignore[arg-type]

    status, known = opencost.read(Api(b"no", 403), [SERVICE], WHERE)  # type: ignore[arg-type]
    assert known is None and status.found and not status.used
    assert status.error == "KubeiQ's account may not read it"
    assert status.grant and "--resource-name=opencost:9003" in status.grant
    assert "-n opencost" in status.grant and "--verb=get" in status.grant

    status, known = opencost.read(Api(b"down", 503), [SERVICE], WHERE)  # type: ignore[arg-type]
    assert known is None and status.error == "It did not answer (503)" and status.grant is None

    def broken(*_: Any) -> str:
        raise OSError("connection reset")

    monkeypatch.setattr(opencost, "fetch", broken)
    status, known = opencost.read(None, [SERVICE], WHERE)  # type: ignore[arg-type]
    assert known is None and status.error == "It did not answer" and status.grant is None

    # A mistake in KubeiQ's own code, or an answer nobody foresaw, is not "it did not answer".
    # It is logged as the error it is, and the page is still priced from KubeiQ's own table.
    said: list[str] = []
    sink = logger.add(lambda message: said.append(str(message)), level="ERROR")
    try:
        for unforeseen in (TypeError("read() takes 1 positional argument"), KeyError("data")):

            def bug(*_: Any, error: Exception = unforeseen) -> str:
                raise error

            monkeypatch.setattr(opencost, "fetch", bug)
            status, known = opencost.read(None, [SERVICE], WHERE)  # type: ignore[arg-type]
            assert known is None and not status.used
            assert status.error == "KubeiQ could not read its answer"
    finally:
        logger.remove(sink)
    assert len(said) == 2 and "Reading OpenCost failed" in said[0] and "TypeError" in said[0]
    monkeypatch.undo()

    api = Api(b"go_goroutines 3\n")
    status, _ = opencost.read(api, [SERVICE], WHERE)  # type: ignore[arg-type]
    assert status.error == "It has no node prices yet"

    status, known = opencost.read(Api(), [SERVICE], WHERE)  # type: ignore[arg-type]
    assert status.used and status.nodes == 1 and known is not None and status.error is None
    # Turned off under Prices: found, and left alone.
    api = Api()
    status, known = opencost.read(api, [SERVICE], WHERE, False)  # type: ignore[arg-type]
    assert status.found and not status.used and known is None and status.error is None
    assert api.paths == []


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
    # Found, shown to the admin as a suggestion, and not read.
    body = client.get("/api/v1/cost/report", params=params).json()
    assert body["source"] == "kubeiq" and not body["opencost"]["used"]
    assert body["opencost"]["suggested"] == [WHERE.model_dump()]
    assert {n["basis"] for n in body["nodes"]} == {"list"}
    dev = sign_in(client, "dev", "dev-password")
    assert dev.get("/api/v1/cost/report", params=params).json()["opencost"]["suggested"] == []

    # Confirming is for admins, is recorded, and takes names only.
    assert dev.put("/api/v1/cost/sources", json={"cluster_id": CLUSTER}).status_code == 403
    assert dev.get("/api/v1/cost/sources", params=params).status_code == 403
    bad = {"namespace": "../kube-system", "name": "opencost", "port": 9003}
    assert confirm(client, opencost=bad).status_code == 422
    assert confirm(client, opencost=WHERE.model_dump()).status_code == 200
    assert client.get("/api/v1/cost/sources", params=params).json() == {
        "opencost": WHERE.model_dump(),
        "dcgm_namespace": None,
    }
    log = client.get("/api/v1/audit").json()
    assert [e["detail"] for e in log if e["action"] == "cost.sources"] == [
        "OpenCost: opencost/opencost:9003. GPU exporter namespace: none"
    ]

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
    seen = dev.get("/api/v1/cost/report", params=params).json()
    assert seen["opencost"]["error"] and seen["opencost"]["grant"] is None
    monkeypatch.setattr(opencost, "fetch", lambda *_: PAGE)

    sheet = client.get("/api/v1/cost/prices").json()["sheet"]
    assert sheet["opencost"] is True
    client.put("/api/v1/cost/prices", json={**sheet, "opencost": False})
    body = client.get("/api/v1/cost/report", params=params).json()
    assert body["source"] == "kubeiq" and body["opencost"] == {
        "found": True,
        "used": False,
        "suggested": [WHERE.model_dump()],
        "namespace": "opencost",
        "name": "opencost",
        "nodes": 0,
        "error": None,
        "grant": None,
    }
    # Taken back: nothing is read again.
    assert confirm(client).status_code == 200
    client.put("/api/v1/cost/prices", json={**sheet, "opencost": True})
    body = client.get("/api/v1/cost/report", params=params).json()
    assert body["source"] == "kubeiq" and not body["opencost"]["found"]
