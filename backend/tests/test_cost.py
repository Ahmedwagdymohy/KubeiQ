"""Cluster Cost: what a cluster costs, who is charged for what, and who may see it (ADR 0060)."""

import asyncio
import gzip
import json
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient

from kubeiq.clusters.registry import get_registry
from kubeiq.db.models import CostLease
from kubeiq.db.session import get_sessionmaker
from kubeiq.products.cost import collect, lease, prices, report, service, trend, usage
from kubeiq.products.cost.allocate import Priced, price
from kubeiq.products.cost.prices import HOURS_PER_MONTH, PriceSheet, node_rates, parse_table
from tests.fake_cost import TABLE, Cluster, container, node, pod, read, shop
from tests.fake_cost import cost_cluster as cost_cluster
from tests.fake_cost import usage as measured
from tests.test_api_tokens import CLUSTER, member, sign_in

MONTH = HOURS_PER_MONTH
SHEET = PriceSheet()
NODE = 0.214  # an m5.xlarge an hour in the test table
# How a 4-core, 16 GB node's price is split: in proportion to the per-resource rates.
_GENERIC = 4 * SHEET.cpu_core_hour + 16 * SHEET.memory_gb_hour
CPU = SHEET.cpu_core_hour * NODE / _GENERIC
MEMORY = SHEET.memory_gb_hour * NODE / _GENERIC


def priced(cluster: Cluster, sheet: PriceSheet = SHEET) -> Priced:
    return price(read(cluster), TABLE, sheet)


def rows(found: Any) -> dict[str, Any]:
    return {r.key: r for r in found.rows}


# --- Prices ------------------------------------------------------------------------------------


def test_a_known_node_gets_its_list_price_split_like_opencost() -> None:
    rates = node_rates(node("a"), 4, 16, 0, TABLE, SHEET)
    assert rates.basis == "list" and rates.hourly == NODE
    assert rates.provider == "aws" and rates.instance == "m5.xlarge"
    assert rates.cpu_core_hour == pytest.approx(CPU)
    # The parts add up to the whole machine.
    assert 4 * rates.cpu_core_hour + 16 * rates.memory_gb_hour == pytest.approx(NODE)


def test_an_unknown_node_gets_the_generic_rates() -> None:
    for unknown in (node("a", instance=None, provider=""), node("a", instance="m99.huge")):
        rates = node_rates(unknown, 4, 16, 0, TABLE, SHEET)
        assert rates.basis == "generic"
        assert rates.hourly == pytest.approx(_GENERIC)


def test_the_price_sheet_wins() -> None:
    own = PriceSheet(mode="custom", cpu_core_hour=0.01, memory_gb_hour=0.001)
    rates = node_rates(node("a"), 4, 16, 0, TABLE, own)
    assert rates.basis == "custom" and rates.hourly == pytest.approx(0.056)
    named = PriceSheet(instances={"m5.xlarge": 0.1})
    assert node_rates(node("a"), 4, 16, 0, TABLE, named).hourly == 0.1
    assert node_rates(node("a"), 4, 16, 0, TABLE, named).basis == "custom"


def test_discounts_currency_and_spot() -> None:
    sheet = PriceSheet(currency="eur", usd_rate=0.9, discount=10, spot_discount=50)
    assert sheet.currency == "EUR"
    assert node_rates(node("a"), 4, 16, 0, TABLE, sheet).hourly == pytest.approx(NODE * 0.9 * 0.9)
    spot = node("a", labels={"karpenter.sh/capacity-type": "spot"})
    rates = node_rates(spot, 4, 16, 0, TABLE, sheet)
    assert rates.spot and rates.hourly == pytest.approx(NODE * 0.9 * 0.9 * 0.5)


def test_a_gpu_node_charges_its_gpu() -> None:
    gpu = node("g", "g5.xlarge", **{"nvidia.com/gpu": "1"})
    cluster = Cluster().put("nodes", gpu)
    cluster.put(
        "pods",
        pod("llm", on="g", containers=[container(limits={"nvidia.com/gpu": "1"})]),
    )
    found = priced(cluster)
    (only,) = found.pods
    assert only.gpus == 1
    rates = found.nodes[0].rates
    assert rates.hourly == 1.123
    assert only.gpu_cost == pytest.approx(rates.gpu_hour) and rates.gpu_hour > 0.9


def test_the_shipped_price_table_is_real() -> None:
    prices.shipped.cache_clear()
    table = prices.shipped()
    info = table.info()
    assert info.prices > 50_000 and set(info.providers) == {"aws", "azure", "gcp"}
    assert 0.05 < (table.price("aws", "us-east-1", "m5.large") or 0) < 0.2
    assert table.price("gcp", "us-central1", "e2-standard-4")
    assert table.price("azure", "eastus", "Standard_D4s_v3")
    assert table.price("aws", "us-east-1", "nope") is None


@pytest.mark.parametrize(
    "data",
    [
        b"not json",
        json.dumps({"version": 2, "currency": "USD"}).encode(),
        json.dumps({"version": 1, "currency": "USD", "updated": "2026-12-01"}).encode(),
        json.dumps(
            {"version": 1, "currency": "USD", "updated": "x", "instances": {"aws": {"r": {"a": 1}}}}
        ).encode(),
        gzip.compress(b"\x00" * (prices.MAX_TABLE_BYTES + 10)),
    ],
)
def test_a_bad_price_table_is_refused(data: bytes) -> None:
    with pytest.raises(prices.TableError):
        parse_table(data)


def test_a_loaded_table_keeps_only_what_is_a_price() -> None:
    doc = {
        "version": 1,
        "currency": "USD",
        "updated": "2027-01-01",
        "instances": {
            "aws": {"eu-west-1": {"m5.large": 0.1, "bad name!": 1, "free": 0, "text": "1"}},
            "other": {"x": {"y": 1}},
        },
    }
    table = parse_table(gzip.compress(json.dumps(doc).encode()))
    assert table.instances == {"aws": {"eu-west-1": {"m5.large": 0.1}}}


# --- Allocation --------------------------------------------------------------------------------


def test_pods_pay_for_what_they_reserve_and_the_rest_is_idle() -> None:
    found = priced(shop())
    by_name = {p.name: p for p in found.pods}
    assert "done" not in by_name  # a finished pod holds nothing
    assert by_name["web-1"].cost == pytest.approx(0.5 * CPU + 1 * MEMORY)
    assert by_name["web-1"].workload.key == "shop/Deployment/web"  # through its ReplicaSet
    assert by_name["train"].workload.kind == "Pod"
    node_a = next(n for n in found.nodes if n.name == "node-a")
    charged = 2 * (0.5 * CPU + MEMORY) + 0.25 * CPU + 0.5 * MEMORY
    assert node_a.allocated == pytest.approx(charged)
    assert node_a.idle == pytest.approx(NODE - charged)
    assert found.compute == pytest.approx(2 * NODE)
    assert found.idle == pytest.approx(2 * NODE - sum(p.cost for p in found.pods))


def test_usage_above_the_request_is_charged_and_never_more_than_the_node() -> None:
    cluster = Cluster().put("nodes", node("node-a"))
    cluster.put("pods", pod("hog", containers=[container(cpu="100m", memory="1Gi")]))
    cluster.measured(measured("hog", app=("2", "1Gi")))
    (hog,) = priced(cluster).pods
    assert hog.cpu_cost == pytest.approx(2 * CPU)

    cluster.put("pods", pod("a", containers=[container(cpu="4", memory="16Gi")]), pod("b"))
    found = priced(cluster)
    assert sum(p.cost for p in found.pods) == pytest.approx(NODE)
    assert found.idle == pytest.approx(0)


def test_without_metrics_prices_rest_on_requests() -> None:
    found = priced(shop(metrics=False))
    assert not found.metrics
    assert all(p.cpu_usage is None for p in found.pods)
    built = report.build("c", found, "namespace", TABLE.updated)
    assert not built.metrics and "priced by what it requests" in built.notes[0]


def test_a_pod_that_is_not_on_a_node_costs_nothing() -> None:
    cluster = (
        Cluster().put("nodes", node("node-a")).put("pods", pod("waiting", on=None, phase="Pending"))
    )
    (waiting,) = priced(cluster).pods
    assert waiting.cost == 0


def test_storage_and_load_balancers_are_priced() -> None:
    found = priced(shop())
    (claim,) = found.claims
    assert claim.cost * MONTH == pytest.approx(100 * 0.04)
    assert [w.key for w in claim.mounted_by] == ["shop/StatefulSet/db"]
    assert found.network == SHEET.load_balancer_hour
    own = PriceSheet(storage_classes={"gp3": 0.08})
    assert priced(shop(), own).claims[0].cost * MONTH == pytest.approx(8)


def test_a_volume_nobody_claims_is_still_paid_for() -> None:
    cluster = shop()
    cluster.put(
        "persistentvolumes",
        {
            "metadata": {"name": "pv-data-db-0"},
            "spec": {"claimRef": {"name": "data-db-0"}, "capacity": {"storage": "100Gi"}},
            "status": {"phase": "Bound"},
        },
        {
            "metadata": {"name": "old"},
            "spec": {"capacity": {"storage": "50Gi"}, "storageClassName": "gp3"},
            "status": {"phase": "Released"},
        },
    )
    found = priced(cluster)
    assert [v.name for v in found.volumes] == ["old"]
    assert found.storage * MONTH == pytest.approx(150 * 0.04)


# --- The report --------------------------------------------------------------------------------


def test_by_namespace_adds_up_to_the_cluster() -> None:
    found = priced(shop())
    built = report.build("c", found, "namespace", TABLE.updated)
    by = rows(built)
    assert set(by) == {"shop", "lab"}
    assert built.whole and built.monthly == pytest.approx(found.total * MONTH)
    assert built.monthly == pytest.approx(sum(r.monthly for r in built.rows) + built.idle_monthly)
    assert by["shop"].storage_monthly == pytest.approx(4) and by["shop"].pods == 3
    assert by["shop"].network_monthly == pytest.approx(SHEET.load_balancer_hour * MONTH)
    assert by["shop"].cpu_usage == pytest.approx(0.62)
    assert 0 < built.idle_share < 1
    assert built.accuracy["list"] > 0.9 and sum(built.accuracy.values()) == pytest.approx(
        1, abs=0.001
    )
    assert [n.name for n in built.nodes] == ["node-a", "node-b"]


def test_by_workload_label_and_node() -> None:
    found = priced(shop())
    by = rows(report.build("c", found, "workload", TABLE.updated))
    assert by["shop/Deployment/web"].pods == 2
    assert by["shop/StatefulSet/db"].storage_monthly == pytest.approx(4)
    assert by["shop/Service/web"].kind == "Service"
    labelled = rows(report.build("c", found, "label", TABLE.updated, label="team"))
    assert set(labelled) == {"store", "data", report.NO_LABEL}
    assert labelled["store"].pods == 2
    on = rows(report.build("c", found, "node", TABLE.updated))
    assert on["node-a"].pods == 3 and on["node-a"].storage_monthly == 0


def test_someone_with_one_namespace_sees_only_it() -> None:
    built = report.build("c", priced(shop()), "namespace", TABLE.updated, namespaces={"lab"})
    assert [r.key for r in built.rows] == ["lab"]
    assert not built.whole and built.nodes == []
    assert built.idle_monthly is None and built.compute_monthly is None
    assert built.monthly == pytest.approx(built.rows[0].monthly)


# --- History -----------------------------------------------------------------------------------


def test_percentile_is_a_measured_value() -> None:
    assert usage.percentile([], 95) == 0
    assert usage.percentile([3.0], 95) == 3.0
    assert usage.percentile([float(i) for i in range(1, 101)], 95) == 95.0
    assert usage.percentile([1.0, 2.0, 10.0], 95) == 10.0


def test_usage_is_kept_by_the_hour(client: TestClient) -> None:
    found = priced(shop())
    start = datetime.now(UTC).replace(minute=0, second=0, microsecond=0) - timedelta(hours=3)

    async def run() -> dict[usage.Series, usage.ContainerUsage]:
        async with get_sessionmaker()() as session:
            for hour in range(3):
                for minute in (0, 5):
                    at = start + timedelta(hours=hour, minutes=minute)
                    assert await usage.record(session, "c", found, at) == 3
            await usage.record(session, "other", found, start)
            got, source = await usage.containers(session, "c", 7)
            assert source == "KubeiQ's own measurements"
            await usage.forget_old(session, start + timedelta(days=31))
            assert (await usage.containers(session, "c", 7))[0] == {}
            return got

    got = asyncio.run(run())
    web = got[("shop", "Deployment", "web", "app")]
    assert web.hours == 3 and web.samples == 6
    assert web.cpu_peak == pytest.approx(0.12) and web.cpu_p95 == pytest.approx(0.12)
    assert web.cpu_mean == pytest.approx(0.11)  # the mean of its two pods
    assert web.memory_peak == 300 * 2**20
    # A pod nobody owns is kept per namespace, not under its own passing name.
    assert ("lab", "Pod", usage.ROLLED_UP, "job") in got


def test_each_day_adds_up_what_was_seen(client: TestClient) -> None:
    found = priced(shop())
    day = datetime(2026, 12, 30, 12, tzinfo=UTC)

    async def run() -> tuple[list[Any], list[Any]]:
        async with get_sessionmaker()() as session:
            for _ in range(3):
                await trend.record(session, "c", found, 2.0, day)
            await trend.record(session, "c", found, 1.0, day + timedelta(days=1))
            whole = await trend.points(session, "c", 400, None)
            lab = await trend.points(session, "c", 400, {"lab"})
            await trend.forget_old(session, day + timedelta(days=500))
            assert await trend.points(session, "c", 4000, None) == []
            return whole, lab

    whole, lab = asyncio.run(run())
    assert [p.day for p in whole] == ["2026-12-30", "2026-12-31"]
    assert whole[0].hours == 6 and whole[0].cost == pytest.approx(found.total * 6)
    assert whole[0].idle == pytest.approx(found.idle * 6)
    train = next(p for p in found.pods if p.name == "train")
    assert lab[0].cost == pytest.approx(train.cost * 6) and lab[0].idle is None


# --- The API -----------------------------------------------------------------------------------


def test_the_report_over_the_api(client: TestClient, cost_cluster: Cluster) -> None:
    member(client, "dev", ["lab"])
    got = client.get("/api/v1/cost/report", params={"cluster_id": CLUSTER})
    assert got.status_code == 200, got.text
    body = got.json()
    assert body["whole"] and body["currency"] == "USD" and body["prices_updated"] == "2026-12-01"
    assert {r["key"] for r in body["rows"]} == {"shop", "lab"}
    assert body["monthly"] == pytest.approx((2 * NODE + 0.025) * MONTH + 4)

    # Read once: the second question is answered from the first reading.
    calls = len(cost_cluster.calls)
    assert (
        client.get(
            "/api/v1/cost/report", params={"cluster_id": CLUSTER, "group": "node"}
        ).status_code
        == 200
    )
    assert len(cost_cluster.calls) == calls

    labels = client.get("/api/v1/cost/labels", params={"cluster_id": CLUSTER}).json()
    assert labels == ["team"]
    missing = client.get("/api/v1/cost/report", params={"cluster_id": CLUSTER, "group": "label"})
    assert missing.status_code == 422


def test_a_namespace_member_sees_their_part_only(client: TestClient, cost_cluster: Cluster) -> None:
    member(client, "dev", ["lab"])
    dev = sign_in(client, "dev", "dev-password")
    body = dev.get("/api/v1/cost/report", params={"cluster_id": CLUSTER}).json()
    assert [r["key"] for r in body["rows"]] == ["lab"]
    assert not body["whole"] and body["nodes"] == [] and body["idle_monthly"] is None
    by_node = dev.get("/api/v1/cost/report", params={"cluster_id": CLUSTER, "group": "node"})
    assert by_node.status_code == 403
    assert dev.get("/api/v1/cost/fleet").json()["clusters"] == []
    other = dev.get("/api/v1/cost/report", params={"cluster_id": "upload:other/other"})
    assert other.status_code == 403


def test_the_fleet(client: TestClient, cost_cluster: Cluster) -> None:
    member(client, "dev", [])
    fleet = client.get("/api/v1/cost/fleet").json()
    (one,) = fleet["clusters"]
    assert one["cluster_id"] == CLUSTER and one["nodes"] == 2 and one["basis"] == "list"
    assert fleet["monthly"] == pytest.approx(one["monthly"])
    cost_cluster.refuse(collect.KINDS["nodes"])
    service.forget_cache()
    (broken,) = client.get("/api/v1/cost/fleet").json()["clusters"]
    assert broken["monthly"] is None and broken["error"]


def test_a_kind_that_cannot_be_read_is_a_gap(client: TestClient, cost_cluster: Cluster) -> None:
    member(client, "dev", [])
    cost_cluster.refuse(collect.KINDS["persistentvolumeclaims"])
    body = client.get("/api/v1/cost/report", params={"cluster_id": CLUSTER}).json()
    assert "read-only role" in body["gaps"]["persistentvolumeclaims"]
    assert body["storage_monthly"] == 0
    cost_cluster.refuse(collect.KINDS["pods"])
    service.forget_cache()
    assert client.get("/api/v1/cost/report", params={"cluster_id": CLUSTER}).status_code == 502


def test_prices_are_for_admins_to_set(client: TestClient, cost_cluster: Cluster) -> None:
    member(client, "dev", [])
    dev = sign_in(client, "dev", "dev-password")
    # The sheet holds negotiated discounts: only admins see it.
    assert dev.get("/api/v1/cost/prices").status_code == 403
    shown = client.get("/api/v1/cost/prices").json()
    assert shown["sheet"]["mode"] == "auto" and not shown["table"]["loaded"]
    sheet = {**shown["sheet"], "mode": "custom", "currency": "eur", "cpu_core_hour": 0.01}
    assert dev.put("/api/v1/cost/prices", json=sheet).status_code == 403
    before = client.get("/api/v1/cost/report", params={"cluster_id": CLUSTER}).json()
    saved = client.put("/api/v1/cost/prices", json=sheet)
    assert saved.status_code == 200 and saved.json()["sheet"]["currency"] == "EUR"
    after = client.get("/api/v1/cost/report", params={"cluster_id": CLUSTER}).json()
    assert after["currency"] == "EUR" and after["monthly"] < before["monthly"]
    assert after["accuracy"] == {"custom": 1.0}
    assert client.put("/api/v1/cost/prices", json={**sheet, "currency": "euro"}).status_code == 422
    assert client.put("/api/v1/cost/prices", json={**sheet, "discount": 100}).status_code == 422
    log = client.get("/api/v1/audit").json()
    assert [e["detail"] for e in log if e["action"] == "cost.prices"] == [
        "Prices saved: custom, EUR"
    ]


def test_an_admin_loads_a_newer_price_table(client: TestClient, cost_cluster: Cluster) -> None:
    member(client, "dev", [])
    doc = {
        "version": 1,
        "currency": "USD",
        "updated": "2027-02-01",
        "instances": {"aws": {"eu-west-1": {"m5.xlarge": 0.428}}},
    }
    before = client.get("/api/v1/cost/report", params={"cluster_id": CLUSTER}).json()
    dev = sign_in(client, "dev", "dev-password")
    assert dev.post("/api/v1/cost/prices/table", content=json.dumps(doc)).status_code == 403
    assert client.post("/api/v1/cost/prices/table", content=b"junk").status_code == 422
    loaded = client.post(
        "/api/v1/cost/prices/table", content=gzip.compress(json.dumps(doc).encode())
    )
    assert loaded.status_code == 200, loaded.text
    assert loaded.json()["table"] == {
        "updated": "2027-02-01",
        "prices": 1,
        "loaded": True,
        "providers": {"aws": 1},
    }
    after = client.get("/api/v1/cost/report", params={"cluster_id": CLUSTER}).json()
    assert after["compute_monthly"] == pytest.approx(2 * before["compute_monthly"])
    prices.forget_cache()  # a restart: it is read from the database again
    assert client.get("/api/v1/cost/prices").json()["table"]["loaded"]
    back = client.delete("/api/v1/cost/prices/table").json()
    assert not back["table"]["loaded"] and back["table"]["updated"] == "2026-12-01"

    old = {**doc, "updated": "2020-01-01"}  # older than the shipped one: never used
    client.post("/api/v1/cost/prices/table", content=json.dumps(old))
    assert not client.get("/api/v1/cost/prices").json()["table"]["loaded"]


def test_the_sampler_records_usage_and_cost(client: TestClient, cost_cluster: Cluster) -> None:
    member(client, "dev", [])

    async def run() -> None:
        assert await service.sample_once(get_registry(), 300) == 1
        # A second copy of KubeiQ, or a second round too soon, does not count the same
        # minutes again: one sample of a cluster per interval.
        assert await service.sample_once(get_registry(), 300) == 0

    asyncio.run(run())
    points = client.get("/api/v1/cost/trend", params={"cluster_id": CLUSTER}).json()["points"]
    (today,) = points
    assert today["hours"] == pytest.approx(300 / 3600)
    assert today["cost"] > 0 and today["idle"] > 0

    async def measured_rows() -> int:
        async with get_sessionmaker()() as session:
            return len((await usage.containers(session, CLUSTER, 1))[0])

    assert asyncio.run(measured_rows()) == 3

    # Removing the cluster takes its history along.
    async def forget() -> None:
        async with get_sessionmaker()() as session:
            await service.forget_clusters(session, {CLUSTER})

    asyncio.run(forget())
    assert client.get("/api/v1/cost/trend", params={"cluster_id": CLUSTER}).json()["points"] == []


def test_two_copies_taking_turns_count_each_minute_once(
    client: TestClient, cost_cluster: Cluster, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Copy A samples, then copy B, then A again. Each has its own memory; the time since the
    last sample comes from the database, so A does not count the time B already counted."""
    member(client, "dev", [])
    took: list[float] = []

    async def record(_session: Any, _cluster: str, _priced: Any, hours: float) -> None:
        took.append(hours * 3600)

    monkeypatch.setattr(trend, "record", record)

    async def back(name: str, seconds: float) -> None:
        async with get_sessionmaker()() as session:
            row = await session.get(CostLease, name)
            assert row is not None
            row.until = datetime.now(UTC) - timedelta(seconds=seconds)
            await session.commit()

    async def run() -> None:
        for _copy in ("a", "b", "a"):
            assert await service.sample_once(get_registry(), 300) == 1
            service.forget_cache()  # the other copy remembers nothing of this one
            await back(f"sample:{CLUSTER}", 1)  # the claim on this interval has run out
            await back(f"sampled:{CLUSTER}", 300)  # and 5 minutes went by

    asyncio.run(run())
    assert took == [pytest.approx(300), pytest.approx(300, abs=5), pytest.approx(300, abs=5)]


def test_a_day_never_holds_more_than_24_hours_or_two_currencies(client: TestClient) -> None:
    found = priced(shop())
    day = datetime(2026, 12, 30, 12, tzinfo=UTC)

    async def run() -> list[tuple[str, float, float]]:
        async with get_sessionmaker()() as session:
            await trend.record(session, "c", found, 20.0, day)
            await trend.record(session, "c", found, 20.0, day)  # sampled twice over
            whole = await trend.of_scope(session, "c", trend.TOTAL, 400, day)
            found.currency = "EUR"
            await trend.record(session, "c", found, 1.0, day)
            return [*whole, *await trend.of_scope(session, "c", trend.TOTAL, 400, day)]

    first, second = asyncio.run(run())
    assert first[2] == 24.0 and first[1] == pytest.approx(found.total * 24)
    # The sheet changed currency: the day starts again, dollars and euros are not added up.
    assert second[2] == 1.0 and second[1] == pytest.approx(found.total)


def test_caches_forget_the_cluster_read_longest_ago() -> None:
    cache: dict[str, int] = {}
    for i in range(service.MAX_CACHED + 5):
        service._keep(cache, f"c{i}", i)
    assert len(cache) == service.MAX_CACHED and "c0" not in cache and "c5" in cache
    service._keep(cache, "c5", 0)  # used again: the newest now
    service._keep(cache, "new", 1)
    assert "c5" in cache and "c6" not in cache


def test_the_lease_lets_one_copy_act(client: TestClient) -> None:
    async def run() -> None:
        assert await lease.take("loop:x", 60, "one")
        assert not await lease.take("loop:x", 60, "two")
        assert await lease.take("loop:x", 60, "one")  # renewed by its holder
        await lease.give_back("loop:x", "one")
        assert await lease.take("loop:x", 0, "two")
        assert await lease.take("loop:x", 60, "one")  # run out: taken over
        async with lease.only("thing"):
            with pytest.raises(lease.BusyError):
                async with lease.only("thing"):
                    pass
        async with lease.only("thing"):  # given back
            pass

    asyncio.run(run())


def test_the_database_adds_usage_up_like_the_rule_says(client: TestClient) -> None:
    """A month of a large cluster is too many rows to load: the sums, the peak and the 95th
    percentile of the hourly peaks come from the database, and are the same numbers."""
    from kubeiq.db.models import CostUsage

    key = ("shop", "Deployment", "web", "app")
    peaks = [0.01 * n for n in range(1, 41)]  # 40 hours
    start = datetime.now(UTC).replace(minute=0, second=0, microsecond=0)

    async def run() -> usage.ContainerUsage:
        async with get_sessionmaker()() as session:
            for back, peak in enumerate(peaks, 1):
                session.add(
                    CostUsage(
                        cluster_id="c",
                        series=usage.series_id(key),
                        namespace=key[0],
                        kind=key[1],
                        name=key[2],
                        container=key[3],
                        hour=start - timedelta(hours=back),
                        samples=2,
                        cpu_sum=peak,
                        cpu_max=peak,
                        memory_sum=200.0,
                        memory_max=100.0 + back,
                    )
                )
            await session.commit()
            return (await usage.containers(session, "c", 7))[0][key]

    got = asyncio.run(run())
    assert got.hours == 40 and got.samples == 80
    assert got.cpu_p95 == pytest.approx(usage.percentile(peaks, 95)) == pytest.approx(0.38)
    assert got.cpu_peak == pytest.approx(0.4) and got.cpu_mean == pytest.approx(sum(peaks) / 80)
    assert got.memory_peak == 140 and got.memory_mean == pytest.approx(100)
    assert got.first == start - timedelta(hours=40) and got.last == start - timedelta(hours=1)
