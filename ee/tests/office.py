"""A licensed KubeiQ with two projects, for the company sign-in tests."""

import asyncio
from collections.abc import Awaitable, Callable
from datetime import date
from typing import Any
from urllib.parse import parse_qs, urlsplit

from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncSession

from conftest import Clock, Start, Vendor
from fake_oidc import CLIENT_ID, CLIENT_SECRET, FakeOidc
from kubeiq.db.session import get_sessionmaker

ADDRESS = "http://testserver"
AFTER_THE_LICENSE = date(2028, 2, 1)
LOGIN = "/api/v1/auth/login"
START = "/api/v1/auth/sso/oidc/start"
CALLBACK = "/api/v1/auth/sso/oidc/callback"


def db[T](work: Callable[[AsyncSession], Awaitable[T]]) -> T:
    async def run() -> T:
        async with get_sessionmaker()() as session:
            return await work(session)

    return asyncio.run(run())


class Office:
    def __init__(self, start: Start, vendor: Vendor, clock: Clock, users: int | None = 10) -> None:
        self.admin, self.clock = start(), clock
        key = vendor.license(
            plan="enterprise",
            features=["sso", "custom-roles"],
            limits={"users": users, "projects": None, "clusters": None},
        )
        assert self.admin.put("/api/v1/settings/license", json={"key": key}).status_code == 200
        self.projects = {
            name: self.admin.post(
                "/api/v1/projects",
                json={"name": name, "scopes": [{"cluster_id": name.lower(), "namespaces": []}]},
            ).json()["id"]
            for name in ("Shop", "Platform")
        }

    def end_the_license(self) -> None:
        self.clock.today = AFTER_THE_LICENSE

    def rule(self, group: str, role: str, project: str | None = None) -> dict[str, Any]:
        return {"group": group, "role": role, "project_id": project and self.projects[project]}

    def rules(self) -> list[dict[str, Any]]:
        return [
            self.rule("kubeiq-viewers", "viewer", "Shop"),
            self.rule("kubeiq-editors", "editor", "Shop"),
            self.rule("kubeiq-platform", "viewer", "Platform"),
            self.rule("kubeiq-admins", "admin"),
        ]

    def put(self, kind: str, **values: Any) -> Any:
        body = {"enabled": True, "address": ADDRESS, "rules": self.rules()} | values
        return self.admin.put(f"/api/v1/settings/sso/{kind}", json=body)

    def turn_on(self, kind: str, **values: Any) -> dict[str, Any]:
        response = self.put(kind, **values)
        assert response.status_code == 200, response.text
        found: dict[str, Any] = response.json()["providers"][kind]
        return found

    def browser(self) -> TestClient:
        return TestClient(self.admin.app, follow_redirects=False)

    def local_user(self, name: str, role: str = "user") -> tuple[str, TestClient]:
        password = f"{name}-password"
        body = {"username": name, "password": password, "role": role}
        user = self.admin.post("/api/v1/users", json=body)
        assert user.status_code == 201, user.text
        browser = self.browser()
        assert browser.post(LOGIN, json={"username": name, "password": password}).status_code == 200
        return user.json()["id"], browser

    def user(self, name: str) -> dict[str, Any]:
        users = self.admin.get("/api/v1/users").json()["users"]
        return next(u for u in users if u["username"] == name)

    def names(self) -> list[str]:
        return [u["username"] for u in self.admin.get("/api/v1/users").json()["users"]]

    def log(self, action: str, ok: bool | None = None) -> list[dict[str, Any]]:
        events = self.admin.get("/api/v1/audit", params={"limit": 200}).json()
        return [e for e in events if e["action"] == action and ok in (None, e["ok"])]


def me(browser: TestClient) -> Any:
    response = browser.get("/api/v1/auth/me")
    return response.json() if response.status_code == 200 else None


def access(browser: TestClient) -> tuple[str, dict[str, str]]:
    found = me(browser)
    return found["role"], {p["project"]: p["role"] for p in found["projects"]}


def error(response: Any) -> str:
    """Why a sign-in was sent back to the login page."""
    assert response.status_code == 303, response.text
    found = parse_qs(urlsplit(response.headers["location"]).query)
    return (found.get("error") or found.get("sso") or [""])[0]


def reason(office: Office) -> str:
    """What the activity log says about the last refused sign-in."""
    return str(office.log("auth.login", ok=False)[0]["detail"])


def oidc_settings(idp: FakeOidc, **more: Any) -> dict[str, Any]:
    return {"issuer": idp.issuer, "client_id": CLIENT_ID, "client_secret": CLIENT_SECRET} | more


def sign_in(office: Office, idp: FakeOidc, next: str = "/") -> tuple[TestClient, Any]:
    browser = office.browser()
    start = browser.get(START, params={"next": next})
    assert start.status_code == 303, start.text
    back = idp.approve(start.headers["location"])
    return browser, browser.get(CALLBACK, params=back)
