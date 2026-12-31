"""Custom roles: making, changing, giving and deleting them, what a license end leaves, and what
company groups give (ADR 0036). What a permission opens is tested in core
(backend/tests/test_permissions.py)."""

import asyncio
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from tests.fake_oidc import FakeOidc

from conftest import Start, Vendor
from kubeiq.auth.access import INCLUDES, PERMISSIONS
from kubeiq.db.models import CustomRole
from kubeiq.db.session import get_sessionmaker
from office import AFTER_THE_LICENSE, Office, me, oidc_settings, sign_in

ROLES = "/api/v1/roles"


def make(admin: TestClient, name: str, *permissions: str) -> dict[str, Any]:
    response = admin.post(ROLES, json={"name": name, "permissions": list(permissions)})
    assert response.status_code == 201, response.text
    found: dict[str, Any] = response.json()
    return found


def change(admin: TestClient, role: dict[str, Any], *permissions: str, name: str = "") -> Any:
    body = {"name": name or role["name"], "permissions": list(permissions)}
    return admin.put(f"{ROLES}/{role['id']}", json=body)


def give(office: Office, project: str, *members: tuple[str, str]) -> Any:
    saved = next(p for p in office.admin.get("/api/v1/projects").json() if p["name"] == project)
    body = {k: saved[k] for k in ("name", "description", "scopes")}
    body["members"] = [{"user_id": user, "role": role} for user, role in members]
    return office.admin.put(f"/api/v1/projects/{saved['id']}", json=body)


def gives(browser: TestClient, cluster: str = "shop") -> set[str]:
    return {
        p
        for one in me(browser)["access"]
        if one["cluster_id"] == cluster
        for p in one["permissions"]
    }


def last(office: Office) -> tuple[str, str, str | None]:
    entry = office.admin.get("/api/v1/audit").json()[0]
    return entry["action"], entry["target"], entry["detail"]


# --- Making them ---------------------------------------------------------------------------------


def test_an_admin_makes_changes_and_deletes_a_role(office: Office) -> None:
    made = make(office.admin, " On call ", "restart", "investigate")
    # What a permission cannot be had without comes along, so the list says what the role gives.
    assert (made["name"], made["built_in"]) == ("On call", False)
    assert made["permissions"] == ["read", "logs", "investigate", "restart"]
    assert last(office) == ("role.create", "On call", "View, Read logs, Investigate, Restart")

    listed = office.admin.get(ROLES).json()
    assert listed["can_manage"] is True
    assert [r["id"] for r in listed["roles"]] == ["viewer", "editor", made["id"]]
    assert {p["id"] for p in listed["permissions"]} == PERMISSIONS

    changed = change(office.admin, made, "logs", "scale", name="Night shift")
    assert changed.json()["permissions"] == ["read", "logs", "scale"]
    assert last(office) == (
        "role.update",
        "Night shift",
        "added Scale; removed Investigate, Restart; was named On call",
    )
    assert office.admin.delete(f"{ROLES}/{made['id']}").status_code == 204
    assert last(office)[:2] == ("role.delete", "Night shift")
    assert change(office.admin, made, "read").status_code == 404
    assert office.admin.delete(f"{ROLES}/{made['id']}").status_code == 404


@pytest.mark.parametrize(
    "name", ["Admin", "editor", "VIEWER", "x", " ", "a" * 41, "a\nb", "on CALL"]
)
def test_names(office: Office, name: str) -> None:
    make(office.admin, "On call", "read")
    refused = office.admin.post(ROLES, json={"name": name, "permissions": ["read"]})
    assert refused.status_code == (409 if name == "on CALL" else 422), refused.text


@pytest.mark.parametrize("permissions", [[], ["users"], ["read", "admin"], ["*"], "read", None])
def test_permissions_that_do_not_exist(office: Office, permissions: Any) -> None:
    refused = office.admin.post(ROLES, json={"name": "Odd", "permissions": permissions})
    assert refused.status_code == 422
    assert len(office.admin.get(ROLES).json()["roles"]) == 2


@pytest.mark.parametrize("built_in", ["viewer", "editor", "admin"])
def test_the_built_in_roles_cannot_be_touched(office: Office, built_in: str) -> None:
    body = {"name": "Mine", "permissions": sorted(PERMISSIONS)}
    assert office.admin.put(f"{ROLES}/{built_in}", json=body).status_code == 404
    assert office.admin.delete(f"{ROLES}/{built_in}").status_code == 404


def test_only_admins_in_person(office: Office) -> None:
    role = make(office.admin, "Everything", *PERMISSIONS)
    user_id, olga = office.local_user("olga")
    assert give(office, "Shop", (user_id, role["id"])).status_code == 200
    assert gives(olga) == PERMISSIONS
    token = office.admin.post("/api/v1/me/tokens", json={"name": "t"}).json()["token"]
    script = TestClient(office.admin.app, headers={"Authorization": f"Bearer {token}"})
    more = {"name": "Mine", "permissions": ["read"]}
    for who, status in ((olga, 403), (script, 403), (office.browser(), 401)):
        assert who.get(ROLES).status_code == status
        assert who.post(ROLES, json=more).status_code == status
        assert who.put(f"{ROLES}/{role['id']}", json=more).status_code == status
        assert who.delete(f"{ROLES}/{role['id']}").status_code == status


def test_what_is_stored_never_gives_what_was_not_chosen(office: Office) -> None:
    """Whichever permissions are picked, saving adds what they include and nothing else."""
    for permission in sorted(PERMISSIONS):
        made = make(office.admin, f"Only {permission}", permission)
        expected, todo = {permission}, [permission]
        while todo:
            more = INCLUDES[todo.pop()] - expected
            expected |= more
            todo += more
        assert set(made["permissions"]) == expected


# --- Giving them ---------------------------------------------------------------------------------


def test_a_member_gets_the_role_and_changes_apply_at_once(office: Office) -> None:
    role = make(office.admin, "On call", "restart")
    user_id, olga = office.local_user("olga")
    assert gives(olga) == set()
    assert give(office, "Shop", (user_id, role["id"])).status_code == 200
    assert last(office) == ("project.update", "Shop", "Members: olga: On call")
    assert gives(olga) == {"read", "restart"} and gives(olga, "platform") == set()
    project = me(olga)["projects"][0]
    assert (project["role"], project["role_name"]) == (role["id"], "On call")
    listed = office.user("olga")["projects"][0]
    assert listed["role_name"] == "On call"

    change(office.admin, role, "logs")
    assert gives(olga) == {"read", "logs"}  # the same open session
    assert give(office, "Shop", (user_id, "viewer")).status_code == 200
    assert last(office)[2] == "Members: olga: Viewer (was On call)"
    assert gives(olga) == {"read", "logs", "investigate"}


def test_a_role_in_use_is_not_deleted(on: Office, idp: FakeOidc) -> None:
    role = make(on.admin, "On call", "restart")
    url = f"{ROLES}/{role['id']}"
    user_id, _ = on.local_user("olga")
    give(on, "Shop", (user_id, role["id"]))
    rules = [on.rule("kubeiq-viewers", "viewer", "Shop"), on.rule("ops", role["id"], "Platform")]
    on.turn_on("oidc", **oidc_settings(idp, rules=rules))
    refused = on.admin.delete(url)
    assert refused.status_code == 409
    assert "project Shop" in refused.json()["detail"]
    assert "OpenID Connect groups" in refused.json()["detail"]
    give(on, "Shop")
    assert on.admin.delete(url).status_code == 409  # the group rule still names it
    on.turn_on("oidc", **oidc_settings(idp, rules=rules[:1]))
    assert on.admin.delete(url).status_code == 204


def test_an_invitation_can_name_a_role(office: Office) -> None:
    role = make(office.admin, "On call", "restart")
    project = office.projects["Shop"]
    body = {"email": "new@acme.io", "role": role["id"], "project_id": project}
    invited = office.admin.post("/api/v1/users/invite", json=body)
    assert invited.status_code == 201, invited.text
    assert last(office) == ("user.invite", "new@acme.io", "On call")
    assert office.user("new@acme.io")["projects"][0]["role_name"] == "On call"
    odd = body | {"email": "odd@acme.io", "role": "r-0123456789abcd"}
    assert office.admin.post("/api/v1/users/invite", json=odd).status_code == 422


# --- The license ---------------------------------------------------------------------------------


def test_the_free_plan_has_no_custom_roles(start: Start) -> None:
    admin = start()
    assert admin.get(ROLES).json()["can_manage"] is False
    refused = admin.post(ROLES, json={"name": "On call", "permissions": ["read"]})
    assert refused.status_code == 402
    assert "Custom roles are part of the Pro plan" in refused.json()["detail"]


def test_after_the_license_people_keep_their_role_and_nobody_gets_more(office: Office) -> None:
    role = make(office.admin, "On call", "restart")
    olga_id, olga = office.local_user("olga")
    petra_id, petra = office.local_user("petra")
    give(office, "Shop", (olga_id, role["id"]))
    office.end_the_license()
    assert gives(olga) == {"read", "restart"}

    url = f"{ROLES}/{role['id']}"
    more = {"name": "Second", "permissions": ["read"]}
    assert office.admin.post(ROLES, json=more).status_code == 402
    assert change(office.admin, role, "exec").status_code == 402
    assert change(office.admin, role, "read").status_code == 402
    both = ((olga_id, role["id"]), (petra_id, role["id"]))
    assert give(office, "Shop", *both).status_code == 402
    assert give(office, "Platform", (olga_id, role["id"])).status_code == 402
    # What only takes away, and the free roles, still work.
    assert give(office, "Shop", (olga_id, role["id"]), (petra_id, "viewer")).status_code == 200
    assert gives(olga) == {"read", "restart"} and "logs" in gives(petra)
    assert give(office, "Shop", (olga_id, "viewer")).status_code == 200
    assert office.admin.delete(url).status_code == 204


def test_the_plan_decides_not_the_list_in_the_key(start: Start, vendor: Vendor) -> None:
    """A Pro key signed before a feature moved into Pro still gets it (auth/plans.py)."""
    kubeiq = start()
    key = vendor.license(plan="pro", features=[])
    assert kubeiq.put("/api/v1/settings/license", json={"key": key}).status_code == 200
    assert kubeiq.get("/api/v1/plan").json()["features"] == ["custom-roles", "sso"]
    body = {"name": "On call", "permissions": ["read"]}
    assert kubeiq.post(ROLES, json=body).status_code == 201


# --- Company groups ------------------------------------------------------------------------------


def test_groups_give_custom_roles_and_several_add_up(on: Office, idp: FakeOidc) -> None:
    restarts, scales = make(on.admin, "Restarts", "restart"), make(on.admin, "Scales", "scale")
    rules = [
        on.rule("restarts", restarts["id"], "Shop"),
        on.rule("scales", scales["id"], "Shop"),
        on.rule("scales", scales["id"], "Platform"),
        on.rule("editors", "editor", "Shop"),
    ]
    on.turn_on("oidc", **oidc_settings(idp, rules=rules))
    assert "restarts: Restarts of Shop" in on.log("settings.sso")[0]["detail"]
    idp.claims["groups"] = ["restarts", "scales"]
    alice, _ = sign_in(on, idp)
    assert gives(alice) == {"read", "restart", "scale"}
    assert gives(alice, "platform") == {"read", "scale"}  # nothing crosses over
    detail = on.log("auth.sso.access")[0]["detail"]
    assert detail == "OpenID Connect groups: Restarts of Shop, Scales of Platform, Scales of Shop"

    # With a role by hand too: it adds up, and the hand-set one stays when the group goes.
    user_id = on.user("alice@acme.io")["id"]
    logs = make(on.admin, "Logs", "logs")
    assert give(on, "Shop", (user_id, logs["id"])).status_code == 200
    assert gives(alice) == {"read", "logs", "restart", "scale"}
    idp.claims["groups"] = ["scales"]
    alice, _ = sign_in(on, idp)
    assert gives(alice) == {"read", "logs", "scale"}
    idp.claims["groups"] = ["scales", "editors"]
    alice, _ = sign_in(on, idp)
    assert gives(alice) == PERMISSIONS


def test_a_group_rule_names_a_role_that_exists(on: Office, idp: FakeOidc) -> None:
    rules = [on.rule("ops", "r-0123456789abcd", "Shop")]
    assert on.put("oidc", **oidc_settings(idp, rules=rules)).status_code == 422
    rules = [on.rule("ops", make(on.admin, "On call", "restart")["id"])]
    assert on.put("oidc", **oidc_settings(idp, rules=rules)).status_code == 422  # no project


def test_after_the_license_a_group_gives_no_new_permission(on: Office, idp: FakeOidc) -> None:
    restarts = make(on.admin, "Restarts", "restart")
    looks = make(on.admin, "Looks", "read")
    shells = make(on.admin, "Shells", "exec")
    rules = [
        on.rule("restarts", restarts["id"], "Shop"),
        on.rule("looks", looks["id"], "Shop"),
        on.rule("shells", shells["id"], "Shop"),
    ]
    on.turn_on("oidc", **oidc_settings(idp, rules=rules))
    idp.claims["groups"] = ["restarts"]
    sign_in(on, idp)
    on.clock.today = AFTER_THE_LICENSE
    for groups, expected in (
        (["restarts"], {"read", "restart"}),
        (["restarts", "shells"], {"read", "restart"}),
        (["shells"], set()),
    ):
        idp.claims["groups"] = groups
        alice, _ = sign_in(on, idp)
        assert gives(alice) == expected, groups
    idp.claims["groups"] = ["restarts"]
    alice, _ = sign_in(on, idp)
    assert gives(alice) == set()  # what was given up does not come back without a license


def test_a_smaller_role_replaces_a_larger_one_after_the_license(on: Office, idp: FakeOidc) -> None:
    looks = make(on.admin, "Looks", "read")
    rules = [on.rule("editors", "editor", "Shop"), on.rule("looks", looks["id"], "Shop")]
    on.turn_on("oidc", **oidc_settings(idp, rules=rules))
    idp.claims["groups"] = ["editors"]
    sign_in(on, idp)
    on.clock.today = AFTER_THE_LICENSE
    idp.claims["groups"] = ["looks"]
    alice, _ = sign_in(on, idp)
    assert gives(alice) == {"read"}


# --- Leftovers -----------------------------------------------------------------------------------


def test_a_reset_removes_custom_roles(office: Office) -> None:
    make(office.admin, "On call", "restart")
    done = office.admin.post("/api/v1/settings/danger/reset", json={"confirm": "reset workspace"})
    assert done.status_code in {200, 204}, done.text

    async def left() -> list[str]:
        async with get_sessionmaker()() as session:
            return list(await session.scalars(select(CustomRole.name)))

    assert asyncio.run(left()) == []
