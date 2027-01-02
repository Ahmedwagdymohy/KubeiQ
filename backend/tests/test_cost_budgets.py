"""Cluster Cost: budgets, anomalies and the weekly digest (ADR 0064)."""

import asyncio
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from kubeiq.clusters.registry import get_registry
from kubeiq.db.models import AlertOutbox, CostBudget, CostDaily
from kubeiq.db.session import get_sessionmaker
from kubeiq.products.cost import budgets, service, trend
from kubeiq.products.cost.budgets import AlertSettings, Anomaly
from tests.fake_cost import Cluster
from tests.fake_cost import cost_cluster as cost_cluster
from tests.test_api_tokens import CLUSTER, member, sign_in

NOW = datetime(2026, 12, 16, 12, tzinfo=UTC)  # a Wednesday; December has 31 days
RULES = AlertSettings()


def row(monthly: float, namespace: str | None = None) -> CostBudget:
    return CostBudget(
        id="b1", cluster_id="c1", namespace=namespace, name="Shop", monthly=monthly, currency="USD"
    )


def days(first: int, last: int, cost: float, hours: float = 24) -> list[tuple[str, float, float]]:
    return [(f"2026-12-{d:02d}", cost, hours) for d in range(first, last + 1)]


# --- Budgets -----------------------------------------------------------------------------------


def test_a_budget_adds_up_this_month_and_forecasts_the_rest() -> None:
    past = [("2026-11-30", 99.0, 24.0), *days(1, 15, 10.0)]
    b = budgets.measure(row(400), past, 0.5, NOW)
    assert b.spent == 150 and b.seen_days == 15 and b.month_days == 31
    assert b.elapsed_days == 15.5
    assert b.forecast == pytest.approx(150 + 0.5 * 16 * 24)  # the 16 days not seen yet
    assert b.run_rate == 365 and b.state == "ok"


def test_the_states_of_a_budget() -> None:
    past = days(1, 15, 10.0)
    assert budgets.measure(row(400), past, 0.5, NOW).state == "ok"
    assert budgets.measure(row(300), past, 0.5, NOW).state == "forecast"  # ends at 342
    assert budgets.measure(row(180), past, 0.0, NOW).state == "near"  # 83% spent, no more coming
    assert budgets.measure(row(150), past, 0.5, NOW).state == "over"


def test_days_kubeiq_did_not_see_are_estimated_in_the_forecast_only() -> None:
    # Connected on the 14th: two days seen, and 29 days at today's rate in the forecast.
    b = budgets.measure(row(1000), days(14, 15, 10.0), 1.0, NOW)
    assert b.spent == 20 and b.seen_days == 2
    assert b.forecast == pytest.approx(20 + 29 * 24)
    assert budgets.measure(row(1000), [], 0.0, NOW).forecast == 0


def test_a_budget_message_says_it_once_a_month_per_state() -> None:
    assert (
        budgets.budget_alert(budgets.measure(row(400), days(1, 15, 10.0), 0.5, NOW), "prod") is None
    )
    over = budgets.measure(row(150, "shop"), days(1, 15, 10.0), 0.5, NOW)
    alert = budgets.budget_alert(over, "prod")
    assert alert is not None and alert.rule == "cost.budget"
    assert alert.key.startswith("cost.budget:b1:") and alert.key.endswith(":over")
    assert alert.title == "Shop is over its budget"
    assert "namespace shop in prod: 150 USD spent of 150 USD" in alert.text
    assert "not the cloud bill" in alert.text and alert.link == "/cost#budgets"
    near = budgets.budget_alert(budgets.measure(row(180), days(1, 15, 10.0), 0.0, NOW), "prod")
    assert near is not None and near.title == "Shop has used 83% of its budget"


# --- Anomalies ---------------------------------------------------------------------------------


def test_a_day_that_cost_clearly_more_than_the_week_before_is_an_anomaly() -> None:
    past = {
        "*": [*days(8, 14, 100.0), *days(15, 15, 144.0)],
        "shop": [*days(8, 14, 40.0), *days(15, 15, 60.0)],
        "lab": [*days(8, 14, 1.0), *days(15, 15, 2.4)],
    }
    hourly = {"*": 6.0, "shop": 2.5, "lab": 0.1, "*idle": 99.0}
    found = budgets.anomalies(past, hourly, RULES, NOW)
    assert [a.scope for a in found] == ["*", "shop"]  # lab doubled, by 1.40 a day: not worth it
    assert found[0] == Anomaly(scope="*", daily=144, usual=100, days=7)
    assert round(100 * found[1].more) == 50


def test_what_it_costs_this_minute_is_not_an_anomaly() -> None:
    """A batch job at the moment of the look is a peak. A day is compared with days."""
    steady = {"*": days(8, 15, 100.0)}
    assert budgets.anomalies(steady, {"*": 50.0}, RULES, NOW) == []


def test_no_anomaly_without_enough_full_days() -> None:
    hourly = {"*": 10.0}
    assert budgets.anomalies({"*": days(14, 15, 100.0)}, hourly, RULES, NOW) == []
    # Days that were only partly seen do not make an average.
    partly = {"*": [*days(8, 14, 50.0, hours=12), *days(15, 15, 144.0)]}
    assert budgets.anomalies(partly, hourly, RULES, NOW) == []
    # Yesterday itself was not seen whole: nothing to compare.
    half = {"*": [*days(8, 14, 100.0), *days(15, 15, 144.0, hours=12)]}
    assert budgets.anomalies(half, hourly, RULES, NOW) == []
    # Today is part of neither side.
    today = {"*": [*days(11, 14, 100.0), *days(15, 15, 144.0), ("2026-12-16", 5.0, 24.0)]}
    assert [a.usual for a in budgets.anomalies(today, hourly, RULES, NOW)] == [100]
    # A small rise is not one.
    small = {"*": [*days(8, 14, 100.0), *days(15, 15, 120.0)]}
    assert budgets.anomalies(small, hourly, RULES, NOW) == []
    wide = AlertSettings(anomaly_percent=10)
    assert len(budgets.anomalies(small, hourly, wide, NOW)) == 1


def test_one_anomaly_message_a_day_names_what_rose() -> None:
    found = [
        Anomaly(scope="*", daily=144, usual=100, days=7),
        Anomaly(scope="shop", daily=60, usual=40, days=7),
    ]
    alert = budgets.anomaly_alert(found, "c1", "prod", "USD", NOW)
    assert alert is not None and alert.key == "cost.anomaly:c1:2026-12-16"
    assert alert.title == "prod cost 44% more yesterday than on a usual day"
    assert "shop: 60.00 USD yesterday, 40.00 USD on an average day of the 7 before (50% more)" in (
        alert.text
    )
    only = budgets.anomaly_alert(found[1:], "c1", "prod", "USD", NOW)
    assert only is not None and only.title.startswith("Namespace shop in prod cost 50% more")
    assert budgets.anomaly_alert([], "c1", "prod", "USD", NOW) is None


def test_a_budget_in_another_currency_is_not_compared() -> None:
    """The sheet went from dollars to euros. KubeiQ does not convert: the budget says so, is
    never "over" because of it, and sends nothing."""
    b = budgets.measure(row(150), days(1, 15, 10.0), 0.5, NOW, "EUR")
    assert b.state == "unknown" and b.spent == 0 and b.sheet_currency == "EUR"
    assert budgets.budget_alert(b, "prod") is None
    same = budgets.measure(row(150), days(1, 15, 10.0), 0.5, NOW, "USD")
    assert same.state == "over" and same.sheet_currency is None


# --- The digest --------------------------------------------------------------------------------


def test_the_digest_is_due_once_its_hour_has_come() -> None:
    monday = datetime(2026, 12, 14, 7, 59, tzinfo=UTC)
    assert budgets.digest_due(RULES, monday) is None
    assert budgets.digest_due(RULES, monday + timedelta(minutes=1)) == "2026-W51"
    assert budgets.digest_due(RULES, NOW) == "2026-W51"  # missed on Monday: still this week
    friday = AlertSettings(digest_weekday=4, digest_hour=16)
    assert budgets.digest_due(friday, NOW) is None


def test_the_digest_says_last_week_in_a_few_lines() -> None:
    past = {
        "*": [*days(2, 8, 80.0), *days(9, 15, 100.0)],
        "*idle": days(9, 15, 30.0),
        "shop": days(9, 15, 50.0),
        "lab": days(9, 15, 5.0),
    }
    over = budgets.measure(row(150), days(1, 15, 10.0), 0.5, NOW)
    alert = budgets.digest(past, [over], 123.0, "c1", "prod", "USD", "2026-W51", NOW)
    assert alert is not None and alert.key == "cost.digest:c1:2026-W51"
    assert alert.title == "prod cost 700 USD last week"
    assert alert.text.splitlines() == [
        "Last 7 days: 700 USD, 25% more than the 7 days before",
        "Idle: 210 USD (30%)",
        "Most: shop 350 USD, lab 35.00 USD",
        "Could be saved: about 123 USD a month (see Savings)",
        "Budget Shop is over its budget (100% spent)",
        "Estimates from KubeiQ's prices, not the cloud bill.",
    ]
    assert budgets.digest({}, [], None, "c1", "prod", "USD", "2026-W51", NOW) is None


# --- With the database and the API -------------------------------------------------------------


def test_budgets_over_the_api(client: TestClient, cost_cluster: Cluster) -> None:
    member(client, "dev", ["lab"])
    body = {"name": "Whole cluster", "cluster_id": CLUSTER, "monthly": 1000}
    made = client.post("/api/v1/cost/budgets", json=body)
    assert made.status_code == 201, made.text
    assert made.json()["state"] in ("ok", "forecast") and made.json()["namespace"] is None
    assert made.json()["run_rate"] > 0 and made.json()["currency"] == "USD"
    lab = {"name": "Lab", "cluster_id": CLUSTER, "namespace": "lab", "monthly": 50}
    assert client.post("/api/v1/cost/budgets", json=lab).status_code == 201
    params = {"cluster_id": CLUSTER}
    assert [b["name"] for b in client.get("/api/v1/cost/budgets", params=params).json()] == [
        "Lab",
        "Whole cluster",
    ]

    dev = sign_in(client, "dev", "dev-password")
    assert [b["name"] for b in dev.get("/api/v1/cost/budgets", params=params).json()] == ["Lab"]
    assert dev.post("/api/v1/cost/budgets", json=lab).status_code == 403
    assert dev.delete(f"/api/v1/cost/budgets/{made.json()['id']}").status_code == 403

    for bad in ({**body, "monthly": 0}, {**body, "name": ""}, {**body, "cluster_id": "nope"}):
        assert client.post("/api/v1/cost/budgets", json=bad).status_code in (404, 422)
    assert client.delete(f"/api/v1/cost/budgets/{made.json()['id']}").status_code == 204
    assert client.delete(f"/api/v1/cost/budgets/{made.json()['id']}").status_code == 404
    actions = [e["action"] for e in client.get("/api/v1/audit").json()]
    assert actions.count("cost.budget") == 3


def test_alert_settings_over_the_api(client: TestClient) -> None:
    assert client.get("/api/v1/cost/alerts").json()["anomaly_percent"] == 30
    saved = client.put(
        "/api/v1/cost/alerts",
        json={
            "anomaly_percent": 50,
            "anomaly_min_daily": 20,
            "digest_weekday": 4,
            "digest_hour": 9,
        },
    )
    assert saved.status_code == 200 and client.get("/api/v1/cost/alerts").json() == saved.json()
    assert client.put("/api/v1/cost/alerts", json={"anomaly_percent": 1}).status_code == 422


def test_the_sampler_leaves_each_message_once(client: TestClient, cost_cluster: Cluster) -> None:
    member(client, "dev", [])
    client.post(
        "/api/v1/cost/budgets", json={"name": "Tiny", "cluster_id": CLUSTER, "monthly": 0.001}
    )

    async def run() -> tuple[list[str], list[str], list[str]]:
        now = datetime.now(UTC)
        async with get_sessionmaker()() as session:
            seen = await service.see(session, get_registry(), CLUSTER)
            # A week in which the cluster cost a tenth of what it cost yesterday.
            for back in range(1, 9):
                day = (now - timedelta(days=back)).date().isoformat()
                for scope, hourly in trend.spent(seen.priced).items():
                    session.add(
                        CostDaily(
                            cluster_id=CLUSTER,
                            day=day,
                            scope=scope,
                            cost=hourly * (24 if back == 1 else 2.4),
                            hours=24,
                            currency=seen.priced.currency,
                        )
                    )
            await session.commit()
            first = await budgets.check(session, CLUSTER, "staging", seen.priced, 12.0, now)
            again = await budgets.check(session, CLUSTER, "staging", seen.priced, 12.0, now)
            keys = (await session.scalars(select(AlertOutbox.key))).all()
            return [a.rule for a in first], [a.rule for a in again], list(keys)

    first, again, keys = asyncio.run(run())
    assert "cost.budget" in first and "cost.anomaly" in first and again == []
    assert sum(k.startswith("cost.") for k in keys) == len(first)


def test_the_waste_is_worked_out_for_a_digest_once(
    client: TestClient, cost_cluster: Cluster, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The digest is due all week after its hour. The rules behind it are the expensive part
    of a sample: they run for the digest that is still to be written, not at every sample."""
    member(client, "dev", [])
    client.put(
        "/api/v1/cost/alerts",
        json={"anomaly_percent": 30, "anomaly_min_daily": 5, "digest_weekday": 0, "digest_hour": 0},
    )
    sized = 0
    real = service.size

    async def counted(*args: Any, **kw: Any) -> Any:
        nonlocal sized
        sized += 1
        return await real(*args, **kw)

    monkeypatch.setattr(service, "size", counted)

    async def run() -> None:
        async with get_sessionmaker()() as session:
            seen = await service.see(session, get_registry(), CLUSTER)
            # Nothing was recorded last week: there is no digest to write, so no waste either.
            await service._alerts(session, get_registry(), CLUSTER, "staging", seen)
            assert sized == 0
            day = (datetime.now(UTC) - timedelta(days=1)).date().isoformat()
            session.add(CostDaily(cluster_id=CLUSTER, day=day, scope="*", cost=5, hours=24))
            await session.commit()
            for _ in range(3):
                await service._alerts(session, get_registry(), CLUSTER, "staging", seen)

    asyncio.run(run())
    assert sized == 1


def test_removing_a_cluster_removes_its_budgets(client: TestClient, cost_cluster: Cluster) -> None:
    member(client, "dev", [])
    client.post("/api/v1/cost/budgets", json={"name": "A", "cluster_id": CLUSTER, "monthly": 10})

    async def run() -> int:
        async with get_sessionmaker()() as session:
            await service.forget_clusters(session, {CLUSTER})
            return len(await budgets.rows(session))

    assert asyncio.run(run()) == 0


def test_the_rules_are_offered_with_the_product(client: TestClient) -> None:
    offered = {r["id"] for r in client.get("/api/v1/settings/notifications").json()["available"]}
    assert {"cost.budget", "cost.anomaly", "cost.digest"} <= offered
