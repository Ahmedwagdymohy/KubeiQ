"""Which products a KubeiQ runs (ADR 0037): what one that is off takes with it, what stays, and
that the modules do not know each other."""

import ast
import asyncio
import json
import re
import time
from collections.abc import Iterable, Iterator
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.routing import iter_route_contexts
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy import func, select
from starlette.websockets import WebSocketDisconnect

import kubeiq
from kubeiq.agent.prompts import build_assistant_context
from kubeiq.core import config, products
from kubeiq.core.config import Settings
from kubeiq.db.models import Investigation, InvestigationStatus, SecurityScan
from kubeiq.db.session import get_sessionmaker
from kubeiq.intake import triage
from kubeiq.investigations import runner
from kubeiq.main import create_app
from kubeiq.notifications import channels
from kubeiq.notifications import engine as alerts
from kubeiq.notifications.models import Alert, Rules
from kubeiq.products.insights import timeline
from kubeiq.products.registry import PRODUCTS
from kubeiq.products.registry import select as chosen
from kubeiq.products.security import schedule, service
from tests.conftest import AUTH
from tests.test_alert_intake import CLUSTER, Kit, database, group
from tests.test_alert_intake import _fresh as _fresh
from tests.test_alert_intake import firing as failing
from tests.test_alert_intake import kit as kit
from tests.test_api_tokens import new_token, sign_in
from tests.test_mcp import ask, dev_token, session
from tests.test_mcp import cluster as cluster
from tests.test_notifications import SLACK
from tests.test_reports import investigated
from tests.test_runtime_alerts import _deliver, event
from tests.test_sharing import allow, opened, share
from tests.test_watch import NOW, diagnosis, project, report, sync

SOURCE = Path(kubeiq.__file__).parent
ALL = list(products.IDS)
POD = "apiVersion: v1\nkind: Pod\nmetadata: {name: a}\n"
SHOP = "/api/v1/manager/exec?cluster_id=c&namespace=shop&pod=web&container=app"


@pytest.fixture(autouse=True)
def _all_on_again() -> Iterator[None]:
    yield
    products.use(products.IDS)


@pytest.fixture
def only(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> str:
    """Ask for it before ``client``: the products that app starts with."""
    monkeypatch.setenv("KUBEIQ_PRODUCTS", request.param)
    return str(request.param)


def starts_with(ids: str) -> Any:
    return pytest.mark.parametrize("only", [ids], indirect=True)


def without(product: str) -> str:
    return ",".join(i for i in ALL if i != product)


def routes(app: Any) -> set[tuple[str, str]]:
    found = set()
    for context in iter_route_contexts(app.routes):
        for method in context.methods or {"WEBSOCKET"}:
            found.add((method, context.path or ""))
    return found


# --- The setting -------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("value", "on"),
    [
        ("", ALL),
        (" , ", ALL),
        ("manager", ["manager"]),
        ("security, Doctor,", ["doctor", "security"]),
        ("doctor,map,manager,security,cost,upgrades", ALL),
    ],
)
def test_the_list_from_the_environment(
    monkeypatch: pytest.MonkeyPatch, value: str, on: list[str]
) -> None:
    monkeypatch.setenv("KUBEIQ_PRODUCTS", value)
    assert Settings(_env_file=None).products == on


def test_unset_means_everything(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("KUBEIQ_PRODUCTS", raising=False)
    assert Settings(_env_file=None).products == ALL
    assert [p.id for p in PRODUCTS] == ALL


def test_an_unknown_product_stops_the_start(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("KUBEIQ_PRODUCTS", "doctor,mapp")
    config.get_settings.cache_clear()
    with pytest.raises(ValidationError) as stopped:
        create_app()
    config.get_settings.cache_clear()
    said = str(stopped.value)
    assert "KUBEIQ_PRODUCTS has unknown products: mapp" in said
    assert "Valid ones are doctor, map, manager, security, cost, upgrades" in said


# --- Routes ------------------------------------------------------------------------------------

PATHS = {
    "doctor": r"/api/v1/(investigations|diagnose|evidence|fixes|proposals)(/.*)?",
    "map": r"/api/v1/map(/.*)?",
    "manager": r"/api/v1/manager/.*",
    "security": r"/api/v1/security/.*",
    "cost": r"/api/v1/cost/.*",
    "upgrades": r"/api/v1/upgrades(/.*)?",
}


def test_each_product_takes_its_own_routes_and_no_others() -> None:
    everything = routes(create_app(Settings()))
    for product in PRODUCTS:
        rest = [p.id for p in PRODUCTS if p is not product]
        gone = everything - routes(create_app(Settings(products=rest)))
        mine = {r for r in everything if re.fullmatch(PATHS[product.id], r[1])}
        assert gone == mine and gone, product.id
    nothing_else = {r for r in everything if not any(re.fullmatch(p, r[1]) for p in PATHS.values())}
    for path in ("insights/timeline", "health/fleet", "incidents", "shares", "mcp"):
        assert any(path in p or path.split("/")[0] in p for _, p in nothing_else), path


@pytest.mark.parametrize("only", [without(i) for i in ALL], indirect=True)
def test_a_product_that_is_off_answers_like_a_made_up_address(
    only: str, client: TestClient
) -> None:
    (off,) = set(ALL) - set(only.split(","))
    app = create_app(Settings(products=ALL))  # knows every route
    products.use(only.split(","))  # type: ignore[arg-type]
    asked = 0
    for method, path in routes(app):
        if method in ("WEBSOCKET", "HEAD") or not re.fullmatch(PATHS[off], path):
            continue
        answer = client.request(method, re.sub(r"[{}]", "", path), json={})
        assert (answer.status_code, answer.json()) == (404, {"detail": "Not Found"}), path
        asked += 1
    assert asked
    others = {"doctor": "investigations", "map": "map", "manager": "manager/resources"}
    for product, path in others.items():
        there = client.get(f"/api/v1/{path}").json() != {"detail": "Not Found"}
        assert there == (product != off)


@starts_with("doctor,map,security")
def test_no_terminal_without_cluster_manager(only: str, client: TestClient) -> None:
    with (
        pytest.raises(WebSocketDisconnect),
        client.websocket_connect(SHOP, headers={"origin": "http://testserver"}),
    ):
        pass


@starts_with("manager")
def test_the_app_learns_what_is_on(only: str, client: TestClient) -> None:
    assert client.get("/api/v1/auth/me").json()["products"] == ["manager"]
    client.post("/api/v1/users", json={"username": "dev", "password": "dev-password"})
    login = client.post("/api/v1/auth/login", json={"username": "dev", "password": "dev-password"})
    assert login.json()["products"] == ["manager"]


def test_all_of_them_without_the_setting(client: TestClient) -> None:
    assert client.get("/api/v1/auth/me").json()["products"] == ALL


# --- Background work ---------------------------------------------------------------------------


@pytest.mark.parametrize("on", [True, False])
def test_scans_are_scheduled_only_with_cluster_security(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, on: bool
) -> None:
    started: list[str] = []

    async def loop(_: Any) -> None:
        started.append("schedule")

    async def sweep(_: Any) -> None:
        started.append("sweep")

    monkeypatch.setattr(schedule, "run_forever", loop)
    settings = Settings(security_schedule=True, products=ALL if on else ["doctor", "manager"])
    security = next(p for p in PRODUCTS if p.id == "security")
    assert security.prepare is service.sweep
    object.__setattr__(security, "prepare", sweep)  # frozen
    try:
        with TestClient(create_app(settings), headers=AUTH) as app:
            app.get("/api/v1/auth/me")
    finally:
        object.__setattr__(security, "prepare", service.sweep)
    assert started == (["sweep", "schedule"] if on else [])


@pytest.mark.parametrize("on", [True, False])
def test_an_interrupted_investigation_starts_again_only_with_cluster_doctor(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, on: bool
) -> None:
    async def cut_short() -> str:
        async with get_sessionmaker()() as db:
            row = Investigation(cluster_id="c", status=InvestigationStatus.RUNNING)
            db.add(row)
            await db.commit()
            return row.id

    started: list[str] = []
    monkeypatch.setattr(
        runner.InvestigationRunner, "start", lambda self, row: started.append(row.id)
    )
    row = asyncio.run(cut_short())
    settings = Settings(products=ALL if on else ["manager"])
    with TestClient(create_app(settings), headers=AUTH):
        (status,) = database(select(Investigation.status).where(Investigation.id == row))
    assert (started, status) == (([row], "queued") if on else ([], "failed"))


def test_a_removed_cluster_takes_its_scans_along_while_security_is_off(kit: Kit) -> None:
    async def scan() -> None:
        async with get_sessionmaker()() as db:
            db.add(SecurityScan(cluster_id=CLUSTER, started_by="admin"))
            await db.commit()

    asyncio.run(scan())
    with TestClient(create_app(Settings(products=["manager"])), headers=AUTH) as app:
        (stored,) = app.get("/api/v1/settings/kubeconfigs").json()
        assert app.delete(f"/api/v1/settings/kubeconfigs/{stored['id']}").status_code == 204
    assert database(select(func.count()).select_from(SecurityScan)) == [0]


# --- MCP ---------------------------------------------------------------------------------------


def _tools(ids: Iterable[str]) -> set[str]:
    return {tool.name for p in chosen(ids) for tool in p.tools}  # type: ignore[arg-type]


@starts_with("map,security")
def test_mcp_offers_and_runs_only_what_is_there(only: str, cluster: TestClient) -> None:
    calls: list[tuple[str, dict[str, Any]]] = [
        ("investigate", {"cluster": CLUSTER, "namespace": "shop"}),
        ("get_investigation", {"investigation_id": "x"}),
        ("search_objects", {"cluster": CLUSTER, "query": "web"}),
        ("get_object", {"cluster": CLUSTER, "kind": "Pod", "name": "web", "namespace": "shop"}),
        ("get_diagnosis", {"incident_id": "x", "investigation_id": "y"}),
    ]
    token = dev_token(cluster)
    (instructions, _), listed, *answers = session(cluster, token, calls)
    names = {tool["name"] for tool in listed}
    off = _tools(["doctor", "manager"])
    assert {name for name, _ in calls[:4]} <= off and not names & off
    assert _tools(["security"]) == {"list_security_findings"} <= names  # it is on
    assert {"list_clusters", "list_incidents", "get_diagnosis", "get_pod_logs"} <= names
    # Nothing tells a client to use a tool that is not there.
    words = json.dumps(listed) + instructions
    assert not [name for name in off if re.search(rf"\b{name}\b", words)]
    assert all(answer == ("Unknown tool", True) for answer in answers[:4])
    assert answers[4][1] and "Cluster Doctor is not turned on" in answers[4][0]
    text, failed = ask(cluster, token, "list_incidents")
    assert not failed, text


# --- What the platform does without a product ----------------------------------------------------


def test_links_lead_to_overview_when_their_page_is_off(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(config.get_settings(), "app_url", "https://kq.test")
    sync(report(diagnosis()))

    def incident() -> Alert:
        async def run() -> list[Alert]:
            async with get_sessionmaker()() as db:
                later = NOW + timedelta(minutes=9)
                return await alerts.incident_alerts(db, {CLUSTER: "staging"}, Rules(), later)

        (alert,) = asyncio.run(run())
        return alert

    assert (incident().link or "").startswith("https://kq.test/doctor?cluster=")
    products.use(["manager"])
    alert = incident()  # the same alert, with the cause and the fix
    assert alert.link == "https://kq.test/" and "DATABASE_URL" in alert.text
    assert alerts.link("/manager?name=x") == "https://kq.test/manager?name=x"
    assert alerts.link("/security#runtime") == "https://kq.test/"
    assert alerts.link("/settings#ai") == "https://kq.test/settings#ai"


@starts_with("manager")
def test_watch_overview_and_insights_go_on(only: str, client: TestClient) -> None:
    project(client)
    sync(report(diagnosis()))
    (incident,) = client.get("/api/v1/incidents").json()
    assert incident["root_cause"] == "Environment variable DATABASE_URL is missing"
    assert client.get("/api/v1/watch").status_code == 200
    investigated(diagnosis())

    async def entries() -> list[timeline.TimelineItem]:
        async with get_sessionmaker()() as db:
            return await timeline.kubeiq_entries(db, CLUSTER, None, lambda _: True)

    (item,) = asyncio.run(entries())
    assert item.component == "Cluster Doctor" and item.link is None  # it happened, and stays
    products.use(products.IDS)
    assert (asyncio.run(entries())[0].link or "").startswith("/doctor?id=")


def test_alerts_start_nothing_without_cluster_doctor(kit: Kit) -> None:
    products.use(["manager", "security"])
    source = kit.source()
    assert kit.send(source, group(failing())).status_code == 202
    (alert,) = kit.settled(source)
    assert (alert["state"], alert["investigation_id"]) == ("skipped", None)
    assert alert["reason"].startswith("Cluster Doctor is not turned on")
    assert alert["namespace"] == "shop"  # it was matched, so the list says what it is about
    assert kit.scans.asked == [] and database(select(Investigation)) == []

    products.use(products.IDS)  # turned on later: the next repeat is looked into
    kit.send(source, group(failing()))
    (alert,) = kit.settled(source)
    assert alert["state"] == "diagnosed" and len(kit.scans.asked) == 1


def test_falco_without_cluster_security(kit: Kit, monkeypatch: pytest.MonkeyPatch) -> None:
    async def assess(*_: Any) -> triage.Triage:
        raise AssertionError("the model was asked, and nobody could read its answer")

    sent: list[Alert] = []
    monkeypatch.setattr(triage, "assess", assess)
    monkeypatch.setattr(channels, "send", lambda kind, config, alert: sent.append(alert))
    products.use(["doctor"])
    kit.client.post("/api/v1/settings/notifications/channels", json=SLACK)
    rules = Rules(enabled=["runtime.alert"]).model_dump()
    kit.client.put("/api/v1/settings/notifications/rules", json=rules)
    source = kit.source("falco", use_model=True)
    kit.send(source, event())
    (alert,) = kit.settled(source)
    assert alert["state"] == "recorded" and alert["reason"].endswith("only listed here")

    # An admin asked to be told, so the message still goes out. It does not name a missing page.
    deadline = time.monotonic() + 5
    while not _deliver() and time.monotonic() < deadline:
        time.sleep(0.05)
    (message,) = sent
    assert message.text.endswith("Look at it in Falco") and "Security" not in message.text


def test_public_links_outlive_cluster_doctor(client: TestClient) -> None:
    project(client)
    allow(client)
    scan = investigated(diagnosis())
    made = share(client, scan)
    with TestClient(create_app(Settings(products=["manager"])), headers=AUTH) as app:
        assert app.post(f"/api/v1/investigations/{scan}/shares", json={}).status_code == 404
        assert opened(app, made["token"]).status_code == 200
        (listed,) = app.get("/api/v1/shares").json()["items"]
        assert app.delete(f"/api/v1/shares/{listed['id']}").status_code == 204
        assert opened(app, made["token"]).status_code == 404


@pytest.mark.parametrize("on", [True, False])
def test_the_edit_check_needs_cluster_security(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, on: bool
) -> None:
    from kubeiq.core import manifest_checks
    from kubeiq.products.security import manifests

    async def found(after: str, before: str | None) -> manifest_checks.ManifestCheck:
        return manifest_checks.ManifestCheck()

    monkeypatch.setattr(manifests, "check_edit", found)
    settings = Settings(products=ALL if on else ["manager"])
    body = {"cluster_id": "c", "namespace": "shop", "yaml": POD}
    try:
        with TestClient(create_app(settings), headers=AUTH) as app:
            answer = app.post("/api/v1/manager/check", json=body)
    finally:
        create_app(Settings())
    assert answer.status_code == (200 if on else 503), answer.text
    if not on:
        assert answer.json()["detail"] == "No security check is available"


def test_only_rules_that_can_fire_are_offered(client: TestClient) -> None:
    def offered() -> set[str]:
        found = client.get("/api/v1/settings/notifications").json()
        return {rule["id"] for rule in found["available"]}

    everything = offered()
    saved = client.get("/api/v1/settings/notifications").json()["rules"]
    products.use(["map"])
    gone = everything - offered()
    assert gone == {
        "investigation.critical",
        "alert.diagnosed",
        "security.new",
        "security.digest",
        "cost.budget",
        "cost.anomaly",
        "cost.digest",
        "cost.revert",
        "cost.sleep",
        "cost.stuck",
    }
    # Off is not forgotten: they are as they were when the product is back.
    assert client.get("/api/v1/settings/notifications").json()["rules"] == saved


def test_the_assistant_does_not_send_people_to_a_missing_page() -> None:
    assert "Cluster Manager" not in build_assistant_context("staging", None)
    products.use(["doctor"])
    assert "Cluster Manager is not turned on" in build_assistant_context("staging", None)


def test_tokens_still_work_for_what_is_there(client: TestClient) -> None:
    client.post("/api/v1/users", json={"username": "dev", "password": "dev-password"})
    token = new_token(sign_in(client, "dev", "dev-password"))["token"]
    with TestClient(create_app(Settings(products=["map"]))) as app:
        script = {"Authorization": f"Bearer {token}"}
        assert app.get("/api/v1/incidents", headers=script).status_code == 200
        assert app.post("/api/v1/investigations", json={}, headers=script).status_code == 404


# --- Who imports whom ----------------------------------------------------------------------------

# Files that may import products: they put the app together.
ASSEMBLY = {"main.py", "products/registry.py"}
# (importing file, imported product): add a line only with the reason beside it.
EXCEPTIONS: set[tuple[str, str]] = set()


def _imports(file: Path) -> set[str]:
    """Every module a file imports, wherever in the file: a late import is one too."""
    found = set()
    package = ["kubeiq", *file.relative_to(SOURCE).parent.parts]
    for node in ast.walk(ast.parse(file.read_text())):
        if isinstance(node, ast.Import):
            found |= {alias.name for alias in node.names}
        elif isinstance(node, ast.ImportFrom):
            base = node.module or ""
            if node.level:
                up = package[: len(package) - node.level + 1]
                base = ".".join([*up, *([base] if base else [])])
            found |= {base, *(f"{base}.{alias.name}" for alias in node.names)}
    return found


def _product_of(name: str) -> str | None:
    parts = name.split(".")
    known = parts[:2] == ["kubeiq", "products"] and len(parts) > 2 and parts[2] in products.IDS
    return parts[2] if known else None


def test_products_do_not_import_each_other_and_the_platform_imports_none() -> None:
    wrong, checked = set(), 0
    for file in SOURCE.rglob("*.py"):
        where = file.relative_to(SOURCE).as_posix()
        if where in ASSEMBLY:
            continue
        own = _product_of("kubeiq." + where.removesuffix(".py").replace("/", "."))
        used = {p for name in _imports(file) if (p := _product_of(name))} - {own}
        wrong |= {(where, product) for product in used}
        checked += 1
    assert wrong == EXCEPTIONS
    assert checked > 250


def test_the_check_sees_every_way_to_import(tmp_path: Path) -> None:
    assert _product_of("kubeiq.products.registry") is None
    assert _product_of("kubeiq.products.insights.timeline") is None
    for product in products.IDS:
        folder = SOURCE / "products" / product
        assert folder.is_dir() and _product_of(f"kubeiq.products.{product}.api") == product
    found = _imports(SOURCE / "main.py")
    assert "kubeiq.products.security.manifests" in found
