"""Private registries: the password goes in once and comes out only to that registry's scan."""

import asyncio
import base64
import json
import os
import subprocess
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import select

from kubeiq.db.models import RegistryCredential
from kubeiq.db.session import get_sessionmaker
from kubeiq.products.security import registry_access, runner, service, tools, trivy
from kubeiq.products.security.models import ScanResult
from kubeiq.settings import registries
from kubeiq.settings.registries import Credential, clean_host
from tests.test_security import _store, _viewer

URL = "/api/v1/settings/registries"
PASSWORD = "ghp-not-a-real-one'\"$(id)`x`"  # noqa: S105 - and hard for a shell

HUB = "another-one"


def _credential(host: str = "ghcr.io", password: str = PASSWORD) -> Credential:
    return Credential(host=host, username="robot", password=SecretStr(password))


# --- hosts --------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "host"),
    [
        ("ghcr.io", "ghcr.io"),
        (" https://GHCR.io/ ", "ghcr.io"),
        ("registry.example.com:5000", "registry.example.com:5000"),
        ("registry:5000", "registry:5000"),
        ("index.docker.io", "docker.io"),
        ("registry-1.docker.io", "docker.io"),
        ("123456789012.dkr.ecr.eu-west-1.amazonaws.com",) * 2,
    ],
)
def test_hosts(raw: str, host: str) -> None:
    assert clean_host(raw) == host


@pytest.mark.parametrize(
    "raw",
    [
        *("", "registry", "ghcr.io/team", "http://ghcr.io", "user@ghcr.io", "ghcr.io:0"),
        *("ghcr.io:99999", "*.example.com", "ghcr.io'; id", "ghcr.io\nevil.io", "a..b", "-a.io"),
        # Reached without encryption by image tools, or somewhere inside.
        *("localhost:5000", "x.localhost", "registry.local", "127.0.0.1:5000", "10.0.0.5"),
        *("192.168.1.4:5000", "169.254.169.254", "127.1", "[::1]:5000"),
    ],
)
def test_hosts_that_are_refused(raw: str) -> None:
    with pytest.raises(ValueError):
        clean_host(raw)


# --- saving -------------------------------------------------------------------------------------


def _rows() -> list[RegistryCredential]:
    async def read() -> list[RegistryCredential]:
        async with get_sessionmaker()() as session:
            return list((await session.execute(select(RegistryCredential))).scalars())

    return asyncio.run(read())


def test_the_password_is_encrypted_and_never_returned(client: TestClient) -> None:
    body = {"host": "https://ghcr.io", "username": "robot", "password": PASSWORD}
    saved = client.put(URL, json=body)
    assert saved.status_code == 200 and saved.json()["host"] == "ghcr.io"
    answers = saved.text + client.get(URL).text + client.get("/api/v1/activity").text
    assert "ghp-not" not in answers and saved.json()["password_set"] is True
    (row,) = _rows()
    assert "ghp-not" not in row.password and row.org_id

    # Another username needs its own password; the same one may keep it.
    assert client.put(URL, json={"host": "ghcr.io", "username": "other"}).status_code == 422
    assert client.put(URL, json={"host": "ghcr.io", "username": "robot"}).status_code == 200
    assert _rows()[0].password == row.password
    changed = body | {"username": "other", "password": "second"}
    assert client.put(URL, json=changed).json()["username"] == "other"
    assert len(_rows()) == 1

    assert client.delete(f"{URL}/ghcr.io").status_code == 204
    assert client.delete(f"{URL}/ghcr.io").status_code == 404
    assert _rows() == []


def test_a_refused_body_is_not_repeated(client: TestClient) -> None:
    body = {"host": "http://ghcr.io/x", "username": "robot", "password": PASSWORD}
    refused = client.put(URL, json=body)
    assert refused.status_code == 422 and "ghp-not" not in refused.text
    assert client.put(URL, json={"host": "ghcr.io", "username": "robot"}).status_code == 422
    wrong = body | {"host": "ghcr.io", "username": "a\nb"}
    assert client.put(URL, json=wrong).status_code == 422


def test_admins_only(client: TestClient) -> None:
    viewer = _viewer(client, ["shop"])
    body = {"host": "ghcr.io", "username": "robot", "password": "x"}
    assert viewer.get(URL).status_code == 403
    assert viewer.put(URL, json=body).status_code == 403
    assert viewer.delete(f"{URL}/ghcr.io").status_code == 403
    assert TestClient(client.app).get(URL).status_code == 401


def test_a_password_the_key_no_longer_opens(client: TestClient) -> None:
    async def run() -> tuple[list[Credential], list[str]]:
        async with get_sessionmaker()() as session:
            session.add(RegistryCredential(host="a.io", username="a", password="x", created_by="a"))  # noqa: S106
            await session.commit()
            return await registries.credentials(session)

    assert asyncio.run(run()) == ([], ["a.io"])


# --- what a scan gets ---------------------------------------------------------------------------


def _ask(env: dict[str, str], host: str, verb: str = "get") -> tuple[int, str]:
    helper = Path(env["PATH"].split(":")[0]) / "docker-credential-kubeiq"
    done = subprocess.run(  # noqa: S603
        [str(helper), verb], input=host, env=env, capture_output=True, text=True, timeout=10
    )
    return done.returncode, done.stdout


def test_the_helper_answers_for_the_saved_hosts_only(tmp_path: Path) -> None:
    logins = [_credential(), _credential("docker.io", HUB), _credential("r.io:5000", "p")]
    env = registry_access.prepare(logins, tmp_path)
    code, answer = _ask(env, "ghcr.io")
    assert code == 0
    assert json.loads(answer) == {"ServerURL": "ghcr.io", "Username": "robot", "Secret": PASSWORD}
    assert json.loads(_ask(env, "https://index.docker.io/v1/")[1])["Secret"] == HUB
    for other in (
        "evil.io",
        "r.io",
        "r.io:5001",
        "xghcr.io",
        "ghcr.io.evil.io",
        "*",
        "",
        "docker.io",
    ):
        code, answer = _ask(env, other)
        assert code == 1 and "Secret" not in answer, other
    assert _ask(env, "ghcr.io", "list")[0] == 1

    config = json.loads((tmp_path / "docker" / "config.json").read_text())
    assert set(config) == {"credHelpers"}
    assert set(config["credHelpers"]) == {"ghcr.io", "https://index.docker.io/v1/", "r.io:5000"}
    written = "".join(p.read_text() for p in tmp_path.rglob("*") if p.is_file())
    assert "ghp-not" not in written and HUB not in written and "robot" not in written
    assert registry_access.prepare([], tmp_path / "none") == {}


def test_nothing_strange_reaches_the_script(tmp_path: Path) -> None:
    bad = Credential(host="a.io'; id #", username="x", password=SecretStr("y"))
    env = registry_access.prepare([bad], tmp_path)
    assert not any(k.startswith("KUBEIQ_REGISTRY") for k in env)
    assert "id #" not in (tmp_path / "bin" / "docker-credential-kubeiq").read_text()


def test_logs_are_cleaned() -> None:
    pair = base64.b64encode(f"robot:{PASSWORD}".encode()).decode()
    log = f"401 for {PASSWORD} Basic {pair} {json.dumps(PASSWORD)} at ghcr.io"
    cleaned = registry_access.scrub(log, [_credential()])
    assert "ghp-not" not in cleaned and pair not in cleaned and "ghcr.io" in cleaned


class _Proxy:
    def __init__(self, *_: Any) -> None:
        self.refused: dict[str, int] = {}

    def __enter__(self) -> "_Proxy":
        return self

    def __exit__(self, *_: Any) -> None: ...

    def kubeconfig(self) -> dict[str, Any]:
        return {}


def test_only_trivy_gets_them_and_never_on_a_command_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ran: dict[str, tuple[list[str], dict[str, str]]] = {}
    log = (
        'ERROR scan error: unable to find the specified image \\"ghcr.io/a/b:1\\" in '
        f'[\\"remote\\"]: GET https://ghcr.io/token: UNAUTHORIZED {PASSWORD}'
    )

    async def fake(command: list[str], env: dict[str, str], _: float) -> tuple[int, str]:
        name = "trivy" if "k8s" in command else "kubescape"
        ran[name] = (command, env)
        if name == "kubescape":
            return 1, f"failed {PASSWORD}"
        await asyncio.to_thread(Path(command[command.index("--output") + 1]).write_text, "{}")
        return 0, log

    monkeypatch.setattr(runner, "ScanProxy", _Proxy)
    monkeypatch.setattr(runner, "run_process", fake)
    monkeypatch.setattr(tools, "home", lambda: tmp_path)
    monkeypatch.setattr(tools, "resolve", lambda _: Path("/scanner"))

    async def progress(_: str) -> None: ...

    results, runs, _ = asyncio.run(
        runner.scan(None, "c", tools.TOOLS, progress, [_credential()])  # type: ignore[arg-type]
    )
    command, env = ran["trivy"]
    assert (
        "ghp-not" not in " ".join(command)
        and PASSWORD in json.loads(env["KUBEIQ_REGISTRY_0"])["Secret"]
    )
    assert "mirror.gcr.io/aquasec/trivy-db:2" in command  # its database is on ghcr.io too
    assert not {"DOCKER_CONFIG", "KUBEIQ_REGISTRY_0"} & set(ran["kubescape"][1])
    assert [(i.image, i.reason) for r in results for i in r.images_failed] == [
        ("ghcr.io/a/b:1", "access")
    ]
    assert "ghp-not" not in repr(runs)
    assert not os.path.exists(env["DOCKER_CONFIG"])


def test_images_trivy_could_not_read() -> None:
    # As Trivy 0.75.0 logs it.
    line = (
        "2026-12-25T10:10:46+02:00\tERROR\tError during vulnerabilities or misconfiguration scan\t"
        'err="scan error: unable to initialize container image: unable to find the specified image '
        '\\"{image}\\" in [\\"remote\\"]: 1 error occurred:\\n\\t* remote error: {why}\\n\\n"'
    )
    log = "\n".join(
        [
            line.format(image="nginx:1.27", why="dial tcp: lookup index.docker.io: no such host"),
            line.format(image="nginx:1.27", why="dial tcp: lookup index.docker.io: no such host"),
            line.format(image="r.io/unauthorized:1", why="GET https://r.io/v2/: MANIFEST_UNKNOWN"),
            line.format(
                image="r.io/a:1", why="GET https://r.io/v2/a/manifests/1: UNAUTHORIZED: no"
            ),
            line.format(image="r.io/b:1", why="unexpected status code 403 Forbidden"),
        ]
    )
    assert [(i.image, i.reason) for i in trivy.failed_images(log)] == [
        ("nginx:1.27", "other"),
        ("r.io/a:1", "access"),
        ("r.io/b:1", "access"),
        ("r.io/unauthorized:1", "other"),
    ]


def test_images_that_failed_are_for_whole_cluster_access(client: TestClient) -> None:
    from tests.test_security import CLUSTER

    async def add(scan_id: str) -> None:
        async with get_sessionmaker()() as session:
            scan = await session.get(service.SecurityScan, scan_id)
            assert scan is not None and scan.summary is not None
            image = {"image": "r.io/a:1", "reason": "access"}
            scan.summary = scan.summary | {"images_failed": [image]}
            await session.commit()

    viewer = _viewer(client, ["shop"])
    asyncio.run(add(_store(CLUSTER)))
    url = f"/api/v1/security/overview?cluster_id={CLUSTER}"
    assert [i["image"] for i in client.get(url).json()["images_failed"]] == ["r.io/a:1"]
    assert viewer.get(url).json()["images_failed"] == []
    assert ScanResult().images_failed == []
