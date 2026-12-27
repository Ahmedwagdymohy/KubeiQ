"""Permissions and roles (ADR 0036): the built-in roles are what they were, every permission is
checked on the server, roles add up only inside their own scopes, and anything unknown gives
nothing. The commercial package makes the roles (ee/tests/test_roles.py); here they are rows."""

import asyncio
import json
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any, get_args
from urllib.parse import quote

import pytest
from alembic import command
from fastapi.testclient import TestClient
from sqlalchemy import insert, select, text, update
from sqlalchemy.ext.asyncio import create_async_engine

from kubeiq.agent import llm
from kubeiq.auth import deps, repository, roles, tokens
from kubeiq.auth.access import (
    BUILT_IN,
    CHANGES_NOTHING,
    INCLUDES,
    PERMISSIONS,
    Access,
    Grant,
    Permission,
    usable,
    with_included,
)
from kubeiq.auth.passwords import hash_password
from kubeiq.collectors import runner as collectors
from kubeiq.collectors.models import EvidenceBundle, Scope
from kubeiq.db.migrate import alembic_config
from kubeiq.db.models import CustomRole, GroupMembership, Project, User
from kubeiq.db.session import get_sessionmaker
from kubeiq.health import service as health
from kubeiq.products.manager import actions, edit, shell
from kubeiq.products.manager.models import Action
from tests.database import database_url
from tests.fake_cluster import FakeCluster
from tests.test_api_tokens import new_token, sign_in, with_token
from tests.test_fixes import REF, apply, investigated, review, undo
from tests.test_fixes import cluster as web  # noqa: F401 - the Deployment a fix changes
from tests.test_investigations import wait_finished
from tests.test_mcp import CLUSTER, FakeKubernetes, ask
from tests.test_mcp import cluster as connected  # noqa: F401 - the fake Kubernetes API
from tests.test_memory import failing, remembered
from tests.test_memory import step as step_taken
from tests.test_watch import diagnosis, report, sync

EVERY = sorted(PERMISSIONS)
KEYS_YAML = "apiVersion: v1\nkind: Secret\nmetadata: {name: x, namespace: shop}\n"
OTHER = "upload:staging/other"
POD = "apiVersion: v1\nkind: Pod\nmetadata:\n  name: web-1\n  namespace: {}\nspec: {{}}\n"


def without(permission: str) -> frozenset[str]:
    """The largest role that does not give this permission."""
    return frozenset(p for p in PERMISSIONS if permission not in with_included([p]))


def in_db(work: Callable[[Any], Any]) -> Any:
    async def run() -> Any:
        async with get_sessionmaker()() as session:
            found = await work(session)
            await session.commit()
            return found

    return asyncio.run(run())


def role(permissions: Any, name: str = "Operator") -> str:
    """A custom role as ee/ stores it, or as nobody would."""

    async def add(session: Any) -> str:
        row = CustomRole(name=name, permissions=permissions)
        session.add(row)
        await session.flush()
        return row.id

    return str(in_db(add))


def change_role(role_id: str, permissions: Any) -> None:
    where = update(CustomRole).where(CustomRole.id == role_id)
    in_db(lambda s: s.execute(where.values(permissions=permissions)))


class Person:
    """Someone signed in, with a project for each role they are given."""

    def __init__(self, client: TestClient, name: str = "olga") -> None:
        self.client, self.name = client, name

        async def add(session: Any) -> str:  # past the free plan's three users
            row = User(username=name, password_hash=hash_password(f"{name}-password"))
            session.add(row)
            await session.flush()
            return row.id

        self.id = str(in_db(add))
        self.browser = sign_in(client, name, f"{name}-password")
        self.browser.portal = client.portal  # one event loop, or a scan ends with its request

    def given(self, role_id: str, *namespaces: str, cluster: str = CLUSTER) -> str:
        """In the database: without ee/, no route hands out custom roles."""

        async def add(session: Any) -> str:
            scope = {"cluster_id": cluster, "namespaces": list(namespaces)}
            project = Project(name=f"{self.name}-{role_id}-{cluster}"[:60], scopes=[scope])
            project.name += f"-{'-'.join(namespaces)}"[:60]
            session.add(project)
            await session.flush()
            await repository.set_members(session, project.id, [(self.id, role_id)])
            return str(project.id)

        return str(in_db(add))

    def access(self) -> Access:
        async def find(session: Any) -> Access:
            user = await session.get(User, self.id)
            return (await deps.principal_for(session, user)).access

        found = in_db(find)
        assert isinstance(found, Access)
        return found


@pytest.fixture
def app(
    connected: TestClient,  # noqa: F811
    web: FakeCluster,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[TestClient]:
    """A connected cluster, cluster changes on, and nothing that leaves the machine."""

    def no_model(*_: Any, **__: Any) -> None:
        raise AssertionError("a test called a model")

    monkeypatch.setattr(llm, "complete", no_model, raising=False)
    monkeypatch.setattr(actions, "run", lambda _api, action: f"did {action.action}")
    listing = shell.Listing(path="/", entries=[], truncated=False)
    monkeypatch.setattr(shell, "list_dir", lambda *_: listing)
    monkeypatch.setattr(shell, "read_file", lambda *_: b"content")

    def closed(*_: Any) -> None:
        raise RuntimeError("no such shell here")

    monkeypatch.setattr(shell, "open_shell", closed)
    applied = edit.ApplyResult(
        yaml="", object={}, name="x", namespace=None, created=False, dry_run=True
    )
    monkeypatch.setattr(edit, "apply", lambda *_: applied)
    health._cache.clear()
    assert connected.put("/api/v1/settings/changes", json={"enabled": True}).status_code == 200
    yield connected
    health._cache.clear()


# --- The built-in roles are what they always were ----------------------------------------------


def test_the_built_in_roles() -> None:
    assert BUILT_IN["viewer"] == {"read", "logs", "investigate"} == CHANGES_NOTHING
    assert BUILT_IN["editor"] == PERMISSIONS == set(get_args(Permission))
    for name in ("viewer", "editor"):
        # A custom role saved under a built-in name would not change what that name means.
        assert Grant("c", None, name, custom=frozenset({"exec"})).permissions == BUILT_IN[name]
    admin = Access(admin=True)
    assert all(admin.can(p, "any", None) for p in get_args(Permission))


def test_the_catalogue_names_every_permission_once() -> None:
    assert sorted(p.id for p in roles.CATALOGUE) == EVERY
    assert set(INCLUDES) == PERMISSIONS and set(deps._WORDS) == PERMISSIONS
    for one in roles.CATALOGUE:
        assert set(one.includes) == with_included([one.id]) - {one.id}
        assert one.id == "read" or "read" in one.includes  # nothing blind


def test_every_action_has_its_permission() -> None:
    assert set(actions.PERMISSIONS) == set(get_args(Action.model_fields["action"].annotation))
    assert set(actions.PERMISSIONS.values()) == PERMISSIONS - (
        CHANGES_NOTHING | {"notes", "fix", "edit", "files", "exec"}
    )


# --- Every permission, proven: with it alone it works, with everything else it does not ----------

# What one request says: True allowed, False refused.
Probe = Callable[[TestClient], bool]


def answered(response: Any) -> bool:
    refused = response.status_code in {403, 404}
    # Past the access check, a request may still find nothing to work with (no model, no object).
    assert refused or response.status_code in {200, 201, 202, 409, 422, 503}, response.text
    return not refused


def get(route: str, /, **params: Any) -> Probe:
    where = {"cluster_id": CLUSTER, "namespace": "shop"} | params
    return lambda browser: answered(browser.get(f"/api/v1/{route}", params=where))


def post(route: str, /, **body: Any) -> Probe:
    where = {"cluster_id": CLUSTER, "namespace": "shop"} | body
    return lambda browser: answered(browser.post(f"/api/v1/{route}", json=where))


def act(action: str, group: str, resource: str, **more: Any) -> Probe:
    more = {"group": group, "version": "v1", "resource": resource, "name": "web"} | more
    return post("manager/actions", action=action, **more)


def terminal(browser: TestClient) -> bool:
    url = f"/api/v1/manager/exec?cluster_id={CLUSTER}&namespace=shop&pod=web-1&container=app"
    with browser.websocket_connect(url, headers={"origin": "http://testserver"}) as ws:
        message = str(ws.receive_json()["message"])
    refusals = ("do not allow you to open a terminal", "changes are turned off")
    assert "no such shell here" in message or any(r in message for r in refusals), message
    return "no such shell here" in message


def starts_a_scan(browser: TestClient) -> bool:
    body = {"cluster_id": CLUSTER, "namespace": "shop"}
    started = browser.post("/api/v1/investigations", json=body)
    if answered(started):
        wait_finished(browser, started.json()["id"])  # it writes to the database until then
        return True
    return False


def lists_incidents(browser: TestClient) -> bool:
    return bool(browser.get("/api/v1/incidents").json())


def lists_investigations(browser: TestClient) -> bool:
    found = bool(browser.get("/api/v1/investigations").json())
    timeline = browser.get(
        "/api/v1/insights/timeline", params={"cluster_id": CLUSTER, "namespace": "shop"}
    )
    assert timeline.status_code == 200, timeline.text
    assert found == any(e["source"] == "kubeiq" for e in timeline.json())
    return found


POD_IS = {"pod": "web-1", "container": "app"}
NODE = {"namespace": None, "name": "n1"}
PROOF: dict[str, list[Probe]] = {
    "read": [
        get("manager/list", kind="core/v1/pods", group="", version="v1", resource="pods"),
        get("map"),
        get(f"clusters/{quote(CLUSTER)}/namespaces"),
        lambda b: bool(b.get("/api/v1/clusters?check=false").json()),
    ],
    "logs": [get("manager/logs", **POD_IS, tail=10)],
    "investigate": [
        starts_a_scan,
        post("diagnose"),
        post("evidence"),
        post("ai/logs/analyze", **POD_IS),
        post("ai/conversations"),
        lists_incidents,
        lists_investigations,
        get("security/runtime"),
    ],
    "notes": [],  # below: it needs a remembered incident
    "fix": [],  # below: it needs an investigation with a fix
    "edit": [
        post("manager/apply", yaml=POD.format("shop"), existing="web-1"),
        post("manager/check", yaml=KEYS_YAML),
    ],
    "scale": [act("scale", "apps", "deployments", replicas=2)],
    "restart": [act("restart", "apps", "deployments")],
    "jobs": [
        act("trigger", "batch", "cronjobs"),
        act("suspend", "batch", "jobs"),
        act("resume", "batch", "cronjobs"),
    ],
    "delete": [act("delete", "", "pods")],
    "cordon": [act("cordon", "", "nodes", **NODE), act("uncordon", "", "nodes", **NODE)],
    "drain": [act("drain", "", "nodes", **NODE)],
    "files": [
        get("manager/files", **POD_IS),
        get("manager/files/download", **POD_IS, path="/etc/hosts"),
    ],
    "exec": [terminal],
}
WHOLE_CLUSTER = {"cordon", "drain"}


def test_every_permission_has_a_proof() -> None:
    assert set(PROOF) == PERMISSIONS
    assert {p for p, probes in PROOF.items() if not probes} == {"notes", "fix"}


@pytest.mark.parametrize("permission", EVERY)
def test_a_permission_opens_its_routes_and_nothing_else_does(
    app: TestClient, permission: str
) -> None:
    sync(report(diagnosis()))
    investigated(namespace="shop")
    where = [] if permission in WHOLE_CLUSTER else ["shop"]

    with_it, lacks_it = Person(app, "with"), Person(app, "lacks")
    with_it.given(role(sorted(with_included([permission])), "Just this"), *where)
    lacks_it.given(role(sorted(without(permission)), "All but this"), *where)
    for number, probe in enumerate(PROOF[permission]):
        assert probe(with_it.browser), f"{permission} {number}: refused with it"
        assert not probe(lacks_it.browser), f"{permission} {number}: allowed without it"


def test_notes_need_their_permission(app: TestClient) -> None:
    url = f"/api/v1/memory/{remembered(step_taken())}/note"
    failing()
    lacks_it = Person(app, "lacks")
    lacks_it.given(role(sorted(without("notes")), "All but this"), "shop")
    assert lacks_it.browser.put(url, json={"note": "x"}).status_code == 403
    episode = lacks_it.browser.get("/api/v1/incidents").json()[0]["memory"]["episodes"][0]
    assert episode["can_edit"] is False
    writer = Person(app, "writer")
    writer.given(role(sorted(with_included(["notes"])), "Writer"), "shop")
    assert writer.browser.put(url, json={"note": "Import"}).json()["note"] == "Import"


def test_fixes_need_their_permission(app: TestClient, web: FakeCluster) -> None:  # noqa: F811
    investigation = investigated()
    fixer = Person(app, "fixer")
    fixer.given(role(sorted(with_included(["fix"])), "Fixer"), "shop")
    fix_id = review(fixer.browser, investigation).json()["id"]

    lacks_it = Person(app, "lacks")
    lacks_it.given(role(sorted(without("fix")), "All but this"), "shop")
    assert review(lacks_it.browser, investigation).status_code == 403
    assert apply(lacks_it.browser, fix_id).status_code == 403
    assert web.writes == 0
    done = apply(fixer.browser, fix_id)
    assert done.status_code == 200, done.text
    assert undo(lacks_it.browser, fix_id).status_code == 403
    # Applying fixes is not editing: the same person may not change the object any other way.
    body = {"cluster_id": CLUSTER, "yaml": POD.format("shop"), "existing": "web-1"}
    assert fixer.browser.post("/api/v1/manager/apply", json=body).status_code == 403
    assert not act("restart", "apps", "deployments")(fixer.browser)

    # The permission goes: a review already on screen no longer applies.
    in_db(
        lambda s: s.execute(
            update(CustomRole)
            .where(CustomRole.name == "Fixer")
            .values(permissions=["read", "logs", "investigate"])
        )
    )
    assert undo(fixer.browser, fix_id).status_code == 403


# --- Reading without logs or investigations ------------------------------------------------------


def test_looking_only_never_quotes_a_log(app: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """Workload health and the map name reasons that can quote log lines."""
    asked: list[bool] = []
    whole = collectors.collect_evidence

    async def collect(api: Any, scope: Scope, **kw: Any) -> EvidenceBundle:
        asked.append(kw.get("with_logs", True))
        return await whole(api, scope, **kw)

    monkeypatch.setattr(health, "collect_evidence", collect)
    looker, viewer = Person(app, "looker"), Person(app, "viewer")
    looker.given(role(["read"]), "shop")
    viewer.given("viewer", "shop")
    params = {"cluster_id": CLUSTER, "namespace": "shop"}
    for person in (viewer, looker, viewer):  # neither answer is served to the other
        answer = person.browser.get("/api/v1/fleet/health", params=params)
        assert answer.status_code == 200, answer.text
    assert asked == [True, False]

    FakeKubernetes.requests.clear()
    assert looker.browser.get("/api/v1/map", params=params).status_code == 200
    assert not [r for r in FakeKubernetes.requests if r.endswith("/log")]


def test_no_way_around_a_missing_investigate(app: TestClient) -> None:
    """Reports, alerts, the chat, public links and the assistant all quote investigations."""
    investigation = investigated()
    sync(report(diagnosis()))
    assert app.put("/api/v1/settings/sharing", json={"enabled": True}).status_code == 200
    olga = Person(app)
    olga.given(role(sorted(without("investigate"))), "shop")
    one = f"/api/v1/investigations/{investigation}"
    for path in (one, f"{one}/report", f"{one}/events", f"{one}/fixes?incident_id={REF}"):
        assert olga.browser.get(path).status_code == 404, path
    assert olga.browser.post(f"{one}/shares", json={}).status_code == 404
    chat = {"message": "why?", "incident_id": REF}
    assert olga.browser.post(f"{one}/chat", json=chat).status_code in {403, 404}
    assert olga.browser.get("/api/v1/alerts").json() == []
    assert olga.browser.get("/api/v1/incidents").json() == []
    answer = olga.browser.post(
        "/api/v1/security/scans", json={"cluster_id": CLUSTER, "namespace": None}
    )
    assert answer.status_code in {403, 404}


def test_a_public_link_ends_with_its_creators_permission(app: TestClient) -> None:
    investigation = investigated()
    app.put("/api/v1/settings/sharing", json={"enabled": True})
    olga, role_id = Person(app), role(["read", "logs", "investigate"])
    olga.given(role_id, "shop")
    made = olga.browser.post(f"/api/v1/investigations/{investigation}/shares", json={})
    assert made.status_code == 201, made.text
    token = made.json().get("token") or made.json()["url"].rsplit("#", 1)[-1].rsplit("=", 1)[-1]
    anyone = TestClient(app.app)
    assert anyone.post("/api/v1/shared-report", json={"token": token}).status_code == 200
    change_role(role_id, ["read", "logs"])
    assert anyone.post("/api/v1/shared-report", json={"token": token}).status_code == 404


# --- MCP and API tokens --------------------------------------------------------------------------


def test_mcp_tools_follow_the_role(app: TestClient) -> None:
    olga, role_id = Person(app), role(["read", "exec", "files", "delete", "edit"], "No logs")
    olga.given(role_id, "shop")
    token = new_token(olga.browser)["token"]
    where = {"cluster": CLUSTER, "namespace": "shop"}
    refused, failed = ask(app, token, "get_pod_logs", **where, pod="web-1")
    assert failed and "do not allow you to read logs" in refused
    refused, failed = ask(app, token, "investigate", **where)
    assert failed and "do not allow you to investigate" in refused
    assert not [r for r in FakeKubernetes.requests if r.endswith("/log")]

    change_role(role_id, ["read", "logs"])
    assert not ask(app, token, "get_pod_logs", **where, pod="web-1")[1]
    assert ask(app, token, "investigate", **where)[1]


def test_a_token_never_changes_anything_whatever_the_role(app: TestClient) -> None:
    olga = Person(app)
    olga.given(role(EVERY))
    access = olga.access()
    limited = Access(grants=access.grants, read_only=True)
    allowed = {p for p in PERMISSIONS if limited.can(p, CLUSTER, None)}  # type: ignore[arg-type]
    assert allowed == CHANGES_NOTHING
    tokens._recorded.clear()
    script = with_token(app, new_token(olga.browser)["token"])
    assert not PROOF["files"][0](script)
    assert not PROOF["delete"][0](script)
    assert PROOF["logs"][0](script)
    # And never more than its owner.
    in_db(lambda s: s.execute(update(CustomRole).values(permissions=["read"])))
    assert not PROOF["logs"][0](script)


# --- Several roles, and their scopes -------------------------------------------------------------


def test_roles_add_up_but_only_inside_their_own_scope(app: TestClient) -> None:
    olga = Person(app)
    olga.given(role(["read", "logs"], "Logs"), "shop")
    olga.given(role(["read", "restart"], "Restarts"), "shop", "billing")
    olga.given(role(["read", "files", "exec"], "Shell"), "billing", cluster=OTHER)
    access = olga.access()
    assert access.can("logs", CLUSTER, "shop") and access.can("restart", CLUSTER, "shop")
    assert not access.can("logs", CLUSTER, "billing")
    assert access.can("restart", CLUSTER, "billing")
    assert not access.can("exec", CLUSTER, "billing") and access.can("exec", OTHER, "billing")
    assert not access.can("exec", OTHER, "shop")
    assert not access.can("restart", CLUSTER, None) and not access.can("read", CLUSTER, None)
    assert access.namespaces(CLUSTER) == {"shop", "billing"}
    assert access.namespaces(CLUSTER, "logs") == {"shop"}
    assert access.namespaces(CLUSTER, "exec") == set()
    assert access.clusters("exec") == {OTHER} and access.clusters("fix") == set()

    def logs(namespace: str) -> bool:
        return (
            PROOF["logs"][0](olga.browser)
            if namespace == "shop"
            else answered(
                olga.browser.get(
                    "/api/v1/manager/logs",
                    params={"cluster_id": CLUSTER, "namespace": namespace, **POD_IS},
                )
            )
        )

    assert logs("shop") and not logs("billing")
    # The app gets the scopes apart, so it can hide what the server would refuse.
    me = olga.browser.get("/api/v1/auth/me").json()
    seen = {(a["cluster_id"], *a["namespaces"]): a["permissions"] for a in me["access"]}
    assert seen[CLUSTER, "shop"] == ["read", "logs"]
    assert seen[OTHER, "billing"] == ["read", "files", "exec"]


def test_a_role_from_a_group_adds_to_the_one_given_by_hand(app: TestClient) -> None:
    olga = Person(app)
    project = olga.given(role(["read", "logs"], "Logs"), "shop")
    by_group = [role(["read", "restart"], "Restarts"), role(["read", "scale"], "Scales")]

    async def add(session: Any) -> None:
        for one in by_group:
            session.add(GroupMembership(project_id=project, user_id=olga.id, role=one))

    in_db(add)
    access = olga.access()
    given = {p for p in PERMISSIONS if access.can(p, CLUSTER, "shop")}  # type: ignore[arg-type]
    assert given == {"read", "logs", "restart", "scale"}
    # Viewer by hand and Editor by group in one project is just Editor, as before.
    in_db(
        lambda s: repository.set_members(s, project, [(olga.id, "viewer")]),
    )
    in_db(lambda s: _only_group(s, project, olga.id, "editor"))
    assert [g.role for g in olga.access().grants] == ["editor"]


async def _only_group(session: Any, project: str, user: str, role_id: str) -> None:
    for row in list(await session.scalars(select(GroupMembership))):
        await session.delete(row)
    session.add(GroupMembership(project_id=project, user_id=user, role=role_id))


# --- Unknown and broken values fail closed -------------------------------------------------------


@pytest.mark.parametrize(
    ("stored", "gives"),
    [
        (["read", "logs", "launch-missiles"], {"read", "logs"}),
        (["read", "exec"], {"read"}),  # a terminal without files never came from the app
        (["investigate"], set()),
        ([], set()),
        ({"read": True}, set()),
        ("read", set()),
        (["READ", None, 5, ["read"]], set()),
        (["*", "admin"], set()),
    ],
)
def test_what_a_stored_role_gives(app: TestClient, stored: Any, gives: set[str]) -> None:
    assert usable(stored) == gives
    olga = Person(app)
    olga.given(role(stored), "shop")
    access = olga.access()
    assert {p for p in PERMISSIONS if access.can(p, CLUSTER, "shop")} == gives  # type: ignore[arg-type]


def test_a_role_that_does_not_exist_gives_nothing(app: TestClient) -> None:
    olga = Person(app)
    olga.given("r-0123456789abcd", "shop")
    olga.given("superuser")
    assert all(not olga.access().can(p, CLUSTER, "shop") for p in get_args(Permission))
    assert olga.browser.get("/api/v1/clusters?check=false").json() == []
    assert PROOF["read"][0](olga.browser) is False
    names = {p["role_name"] for p in olga.browser.get("/api/v1/auth/me").json()["projects"]}
    assert names == {"Removed role"}
    for access in (Access(admin=True), olga.access()):
        assert not access.can("reboot", CLUSTER, None)  # type: ignore[arg-type]


# --- What no role can do -------------------------------------------------------------------------


def test_a_role_with_everything_is_still_not_an_admin(app: TestClient) -> None:
    olga = Person(app)
    project = olga.given(role(EVERY, "Everything"))
    schema = app.get("/openapi.json").json()["paths"]
    admin_only = (
        "/api/v1/users",
        "/api/v1/roles",
        "/api/v1/projects",
        "/api/v1/audit",
        "/api/v1/settings",
        "/api/v1/alerts/sources",
    )
    # Settings anyone signed in may read or change about themselves, as viewers and editors do.
    vera = Person(app, "vera")
    vera.given("editor")
    checked = 0
    for path, methods in schema.items():
        if not path.startswith(admin_only):
            continue
        for method in methods:
            url = path.replace("{project_id}", project).replace("{", "").replace("}", "")
            body = {} if method == "get" else {"json": {}}
            mine = olga.browser.request(method, url, **body).status_code
            assert mine == vera.browser.request(method, url, **body).status_code, path
            checked += mine == 403
    assert checked > 25
    assert olga.browser.put("/api/v1/settings/changes", json={"enabled": True}).status_code == 403
    assert olga.browser.get("/api/v1/roles").status_code == 403


def test_the_switch_the_confirmation_and_the_audit_hold_for_every_role(app: TestClient) -> None:
    olga = Person(app)
    olga.given(role(EVERY))
    labels = [{"name": "production", "color": "red"}]
    meta = {"cluster_id": CLUSTER, "labels": labels}
    assert app.put("/api/v1/settings/clusters/meta", json=meta).status_code == 200
    body = {"cluster_id": CLUSTER, "action": "restart", "group": "apps", "version": "v1"}
    body |= {"resource": "deployments", "namespace": "shop", "name": "web"}
    unsure = olga.browser.post("/api/v1/manager/actions", json=body)
    assert unsure.status_code == 422 and "production" in unsure.json()["detail"]
    sure = olga.browser.post("/api/v1/manager/actions", json=body | {"confirm": "staging"})
    assert sure.status_code == 200
    assert app.get("/api/v1/audit").json()[0]["action"] == "k8s.restart"

    app.put("/api/v1/settings/changes", json={"enabled": False})
    changes = PERMISSIONS - CHANGES_NOTHING - {"notes", "fix"}
    for permission in sorted(changes):
        assert not PROOF[permission][0](olga.browser), permission
    entries = app.get("/api/v1/audit?limit=200").json()
    refused = [e for e in entries if e["username"] == "olga" and e["action"] != "k8s.restart"]
    assert {e["action"] for e in refused} >= {"k8s.exec", "k8s.files", "k8s.delete", "k8s.drain"}
    assert not any(e["ok"] for e in refused if e["action"].startswith("k8s."))


def test_a_namespaces_editor_cannot_reach_past_it(app: TestClient) -> None:
    """Names that say a namespace and mean the whole cluster."""
    vera = Person(app, "vera")
    vera.given("editor", "shop")
    for action in ("cordon", "uncordon", "drain"):
        assert not act(action, "", "nodes", name="n1", namespace="shop")(vera.browser), action
    node = "apiVersion: v1\nkind: Node\nmetadata:\n  name: n1\n  namespace: shop\n"
    body = {"cluster_id": CLUSTER, "yaml": node, "existing": "n1", "dry_run": False}
    answer = vera.browser.post("/api/v1/manager/apply", json=body)
    assert answer.status_code == 403 and "all namespaces" in answer.json()["detail"]
    entry = app.get("/api/v1/audit").json()[0]
    assert (entry["action"], entry["username"], entry["ok"]) == ("k8s.edit", "vera", False)


def test_yaml_is_no_way_to_drain_a_node(app: TestClient) -> None:
    node = "apiVersion: v1\nkind: Node\nmetadata:\n  name: n1\n"
    body = {"cluster_id": CLUSTER, "yaml": node, "existing": "n1"}
    olga, nina = Person(app), Person(app, "nina")
    olga.given(role(sorted(with_included(["edit"])), "Edits"))
    nina.given(role(sorted(with_included(["edit", "drain"])), "Edits and drains"))
    refused = olga.browser.post("/api/v1/manager/apply", json=body)
    assert refused.status_code == 403 and "drain" in refused.json()["detail"]
    assert nina.browser.post("/api/v1/manager/apply", json=body).status_code == 200


# --- Changing a role, and life without ee/ -------------------------------------------------------


def test_a_changed_role_holds_from_the_next_request(app: TestClient) -> None:
    olga, role_id = Person(app), role(["read", "restart"])
    olga.given(role_id, "shop")
    restart = PROOF["restart"][0]
    assert restart(olga.browser) and not terminal(olga.browser)
    change_role(role_id, ["read", "files", "exec"])
    assert not restart(olga.browser) and terminal(olga.browser)
    in_db(lambda s: s.execute(text("DELETE FROM roles")))
    assert not terminal(olga.browser) and not PROOF["read"][0](olga.browser)


def test_without_the_commercial_package(app: TestClient) -> None:
    """People keep the role they have. Nobody gets one, and taking one away works."""
    olga, role_id = Person(app), role(["read", "logs"])
    olga.given(role_id, "shop")
    assert PROOF["logs"][0](olga.browser)
    listed = app.get("/api/v1/roles").json()
    assert listed["can_manage"] is False
    assert [r["name"] for r in listed["roles"]] == ["Viewer", "Editor", "Operator"]
    assert app.post("/api/v1/roles", json={"name": "Ops", "permissions": ["read"]}).status_code in {
        402,
        405,
    }

    project = next(p for p in app.get("/api/v1/projects").json() if p["name"].startswith("olga"))
    url = f"/api/v1/projects/{project['id']}"
    dev = next(u["id"] for u in app.get("/api/v1/users").json()["users"] if u["username"] == "dev")
    both = [{"user_id": olga.id, "role": role_id}, {"user_id": dev, "role": role_id}]

    def save(members: list[dict[str, str]]) -> int:
        kept = {k: project[k] for k in ("name", "description", "scopes")}
        return app.put(url, json=kept | {"members": members}).status_code

    assert save(both) == 402
    assert save([both[0], both[1] | {"role": "viewer"}]) == 200  # olga keeps hers
    assert save([both[0], both[1] | {"role": "nonsense"}]) == 422
    assert PROOF["logs"][0](olga.browser)
    assert save([both[0] | {"role": "viewer"}]) == 200
    entry = app.get("/api/v1/audit").json()[0]
    assert entry["detail"] == "Members: dev: no access (was Viewer), olga: Viewer (was Operator)"
    assert save([both[0]]) == 402  # and it does not come back by itself


# --- The migration -------------------------------------------------------------------------------


def test_group_memberships_survive_the_upgrade(tmp_path: Path) -> None:
    url = database_url(tmp_path / "old.db")

    async def migrate(up: bool, revision: str, then: Callable[[Any], Any]) -> Any:
        engine = create_async_engine(url)

        def run(connection: Any) -> None:
            config = alembic_config(url)
            config.attributes["connection"] = connection
            (command.upgrade if up else command.downgrade)(config, revision)

        try:
            async with engine.begin() as connection:
                await connection.run_sync(run)
                return await then(connection)
        finally:
            await engine.dispose()

    async def memberships(connection: Any) -> list[tuple[str, str]]:
        rows = await connection.execute(
            text("SELECT user_id, role FROM group_memberships ORDER BY user_id, role")
        )
        return [tuple(r) for r in rows]

    async def seed(connection: Any) -> None:
        await connection.execute(
            insert(User), [{"id": i, "username": i} for i in ("u1", "u2", "u3")]
        )
        await connection.execute(insert(Project).values(id="p1", name="Shop", scopes=[]))
        for user, held in (("u1", "viewer"), ("u2", "editor")):
            await _group(connection, user, held)

    async def _group(connection: Any, user: str, held: str) -> None:
        await connection.execute(
            text(
                "INSERT INTO group_memberships (project_id, user_id, org_id, role) "
                "VALUES ('p1', :user, 'default', :role)"
            ),
            {"user": user, "role": held},
        )

    async def add_custom(connection: Any) -> list[tuple[str, str]]:
        found = await memberships(connection)
        for user, held in (("u1", "editor"), ("u2", "r-abc"), ("u3", "r-abc")):
            await _group(connection, user, held)
        columns = "project_id, user_id, org_id, role"
        await connection.execute(
            text(f"INSERT INTO project_members ({columns}) VALUES ('p1','u3','default','r-abc')")  # noqa: S608
        )
        return found

    async def after_downgrade(connection: Any) -> list[tuple[str, str]]:
        # Older versions take any role they do not know for a viewer: it must not be there.
        members = await connection.scalar(text("SELECT count(*) FROM project_members"))
        assert members == 0
        return await memberships(connection)

    asyncio.run(migrate(True, "0030", seed))
    before = [("u1", "viewer"), ("u2", "editor")]
    assert asyncio.run(migrate(True, "0032", add_custom)) == before
    assert asyncio.run(migrate(False, "0030", after_downgrade)) == [
        ("u1", "editor"),
        ("u2", "editor"),
    ]
    assert len(asyncio.run(migrate(True, "0032", memberships))) == 2


def test_permissions_are_stored_as_json(app: TestClient) -> None:
    role_id = role(["read"])
    found = in_db(
        lambda s: s.scalar(select(CustomRole.permissions).where(CustomRole.id == role_id))
    )
    assert json.dumps(found) == '["read"]' and len(role_id) <= 16
