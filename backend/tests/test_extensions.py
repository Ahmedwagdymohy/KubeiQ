"""The extension point for commercial code, and the core without any (ADR 0020)."""

import ast
import asyncio
import os
import shutil
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi import APIRouter
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncSession

from kubeiq.auth import plan
from kubeiq.core.extensions import PACKAGE, Extensions
from kubeiq.main import create_app
from tests.conftest import AUTH
from tests.test_auth import _sign_in

SOURCE = Path(__file__).resolve().parents[1] / "src"


class Source:
    """A plan source whose answer a test can change while the app runs."""

    accepts_keys = True
    loaded = 0

    def __init__(self, **limits: int | None) -> None:
        self.now = plan.Entitlements(
            plan="Pro",
            limits=plan.Limits(**{"users": 3, "projects": 1, "clusters": 3} | limits),
            features=frozenset({"custom-roles"}),
            hint="Ask for a larger license",
        )

    async def load(self, session: AsyncSession) -> None:
        self.loaded += 1

    def entitlements(self) -> plan.Entitlements:
        return self.now


@pytest.fixture(autouse=True)
def _back_to_no_source() -> Iterator[None]:
    yield
    plan.use(None)


def test_core_never_imports_the_commercial_package() -> None:
    for file in SOURCE.rglob("*.py"):
        for node in ast.walk(ast.parse(file.read_text())):
            names = []
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom):
                names = [node.module or ""]
            assert not [n for n in names if n.split(".")[0] in (PACKAGE, "ee")], file


WITHOUT_EE = """
import importlib.util, sys
from pathlib import Path
import kubeiq
assert Path(kubeiq.__file__).is_relative_to(Path(sys.argv[1])), "runs the copy, not the checkout"
from fastapi.testclient import TestClient
from kubeiq.main import app
from kubeiq.auth import plan
assert importlib.util.find_spec("kubeiq_ee") is None
with TestClient(app, headers={"Authorization": "Bearer key"}) as client:
    assert client.post("/api/v1/projects", json={"name": "One"}).status_code == 201
    assert client.post("/api/v1/projects", json={"name": "Two"}).status_code == 402
    assert client.post("/api/v1/users", json={"username": "dev"}).status_code == 201
    usage = client.get("/api/v1/plan").json()
    assert (usage["plan"], usage["license"], usage["accepts_keys"]) == ("Free", None, False)
    assert [usage[k]["max"] for k in ("users", "projects", "clusters")] == [None, 1, 5]
    assert usage["pricing_url"] and usage["features"] == []
    assert client.put("/api/v1/settings/license", json={"key": "x"}).status_code == 404
    # One OpenID Connect provider is core (ADR 0039); the paid kinds are not there.
    assert client.get("/api/v1/settings/oidc").json()["by_groups"] is False
    assert client.get("/api/v1/settings/sso").status_code == 404
    assert [p["name"] for p in client.get("/api/v1/plans").json()["plans"]][0] == "Free"
    reset = {"confirm": "reset workspace"}
    assert client.post("/api/v1/settings/danger/reset", json=reset).status_code == 204
assert not plan.has_feature("sso")
print("free plan works")
"""


def test_the_core_runs_as_the_free_plan_with_ee_removed(tmp_path: Path) -> None:
    """A real start of a copy of the backend that has no ee/ next to it, with a license key set."""
    copy = tmp_path / "repo" / "backend" / "src"
    shutil.copytree(SOURCE, copy, ignore=shutil.ignore_patterns("__pycache__"))
    env = os.environ | {
        "PYTHONPATH": str(copy),
        "KUBEIQ_DATABASE_URL": f"sqlite+aiosqlite:///{tmp_path}/kubeiq.db",
        "KUBEIQ_DATA_DIR": str(tmp_path),
        "KUBEIQ_MASTER_KEY": "key",
        "KUBEIQ_KUBECONFIG": str(tmp_path / "missing"),
        "KUBEIQ_LICENSE_KEY": "kql1.some.license.key",
    }
    run = subprocess.run(  # noqa: S603 - our own interpreter and script
        [sys.executable, "-c", WITHOUT_EE, str(copy)],
        env=env,
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert run.returncode == 0, run.stderr
    assert "free plan works" in run.stdout


def test_an_extension_raises_limits_and_adds_signed_in_routes(client: TestClient) -> None:
    router = APIRouter(prefix="/extra")
    router.add_api_route("", lambda: {"ok": True})
    source = Source(users=None, projects=2)
    app = create_app(extensions=Extensions(plan_source=source, routers=[router]))
    with TestClient(app, headers=AUTH) as pro:
        assert source.loaded == 1
        assert TestClient(app).get("/api/v1/extra").status_code == 401
        assert pro.get("/api/v1/extra").json() == {"ok": True}

        for name in ("a1", "b1", "c1", "d1"):
            assert pro.post("/api/v1/users", json={"username": name}).status_code == 201
        for name in ("One", "Two"):
            assert pro.post("/api/v1/projects", json={"name": name}).status_code == 201
        third = pro.post("/api/v1/projects", json={"name": "Three"})
        assert third.status_code == 402
        assert third.json()["detail"] == (
            "The Pro plan allows 2 projects. Ask for a larger license"
        )
        usage = pro.get("/api/v1/plan").json()
        assert usage["users"] == {"used": 5, "max": None}
        assert usage["features"] == ["custom-roles"]
        assert usage["pricing_url"] == "https://kubeiq.wagdy.tech/pricing"  # no license key
        assert pro.get("/api/v1/users").json()["max_users"] is None
        assert plan.has_feature("custom-roles") and not plan.has_feature("sso")

        reset = pro.post("/api/v1/settings/danger/reset", json={"confirm": "reset workspace"})
        assert reset.status_code == 204
        assert source.loaded == 2  # the saved license went with the settings


def test_an_extension_runs_beside_the_app_and_may_finish_when_it_stops(client: TestClient) -> None:
    seen = []

    async def beside() -> None:
        seen.append("started")
        try:
            await asyncio.sleep(60)
        except asyncio.CancelledError:
            await asyncio.sleep(0.05)  # finishing what it was in the middle of
            seen.append("finished")
            raise

    async def broken() -> None:
        raise RuntimeError("an extension's problem, not the app's")

    with TestClient(create_app(extensions=Extensions(tasks=[beside, broken])), headers=AUTH) as app:
        assert app.get("/api/v1/plan").status_code == 200
        assert seen == ["started"]
    assert seen == ["started", "finished"]


def test_a_smaller_plan_takes_nothing_away(client: TestClient) -> None:
    """Back to Free with 2 projects and 6 clusters: all keep working, adding stops."""
    source = Source(users=None, projects=None, clusters=None)
    app = create_app(extensions=Extensions(plan_source=source))
    with TestClient(app, headers=AUTH) as pro:

        def scopes(*ids: str) -> list[dict[str, object]]:
            return [{"cluster_id": c, "namespaces": []} for c in ids]

        users = [
            pro.post("/api/v1/users", json={"username": n, "password": "dev-password"}).json()
            for n in ("a1", "b1", "c1", "d1")
        ]
        last = {"user_id": users[-1]["id"], "role": "viewer"}
        one = pro.post(
            "/api/v1/projects", json={"name": "One", "scopes": scopes("a", "b", "c")}
        ).json()
        two = pro.post(
            "/api/v1/projects",
            json={"name": "Two", "scopes": scopes("d", "e", "f"), "members": [last]},
        ).json()

        source.now = plan.Entitlements()

        browser = _sign_in(pro, "d1", "dev-password")
        access = browser.get("/api/v1/auth/me").json()["access"]
        assert [a["cluster_id"] for a in access] == ["d", "e", "f"]
        assert len(pro.get("/api/v1/projects").json()) == 2

        def save(project: dict[str, str], *ids: str) -> int:
            body = {"name": project["name"], "scopes": scopes(*ids), "members": [last]}
            return pro.put(f"/api/v1/projects/{project['id']}", json=body).status_code

        assert save(two, "d", "e", "f") == 200  # editing what is there
        assert save(one, "a", "b", "c", "d") == 200  # sharing a cluster is not adding one
        assert save(one, "a", "b", "c", "g") == 402
        assert pro.post("/api/v1/users", json={"username": "e1"}).status_code == 201  # no limit
        assert pro.post("/api/v1/projects", json={"name": "Three"}).status_code == 402
        reset = pro.patch(f"/api/v1/users/{users[0]['id']}", json={"reset_password": True})
        assert reset.status_code == 200
