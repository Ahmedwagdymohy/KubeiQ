"""The KubeiQ Agent end to end: KubeiQ works with a cluster it cannot reach (ADR 0017).

KubeiQ runs here without any kubeconfig, behind the real Caddyfile; the agent runs in the test
cluster and dials out to it. Needs Docker, a kind cluster and the agent image loaded into it:

    docker build -t kubeiq-agent:e2e agent
    kind load docker-image kubeiq-agent:e2e --name kubeiq-e2e
    KUBEIQ_E2E_KUBECONFIG=... KUBEIQ_E2E_AGENT_IMAGE=kubeiq-agent:e2e \\
        uv run pytest tests/e2e/test_agent.py -v

The tests share one installed agent and run in order.
"""

import asyncio
import json
import os
import signal
import socket
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import httpx
import pytest
from kubernetes import config as k8s_config
from kubernetes.client import Configuration
from websockets.asyncio.client import connect

from tests.e2e.test_examples import KUBECONFIG, LOCAL_HOSTS, sh

IMAGE = os.environ.get("KUBEIQ_E2E_AGENT_IMAGE", "")
ROOT = Path(__file__).resolve().parents[3]
CLUSTER = "agent:e2e"
MASTER_KEY = "e2e-agent-master-key"
PROXY = "kubeiq-e2e-proxy"
DEMO = "kubeiq-agent-e2e"
POD = f"""
apiVersion: v1
kind: Namespace
metadata: {{name: {DEMO}}}
---
apiVersion: v1
kind: Secret
metadata: {{name: private, namespace: {DEMO}}}
stringData: {{password: do-not-read-me}}
---
apiVersion: v1
kind: Pod
metadata: {{name: ticker, namespace: {DEMO}}}
spec:
  terminationGracePeriodSeconds: 0
  containers:
    - name: main
      image: busybox:1.36
      command: [sh, -c, "i=0; while true; do echo tick $i; i=$((i+1)); sleep 1; done"]
"""

pytestmark = pytest.mark.skipif(
    not (KUBECONFIG and IMAGE), reason="KUBEIQ_E2E_KUBECONFIG and KUBEIQ_E2E_AGENT_IMAGE not set"
)


def wait_for(what: str, check: Callable[[], Any], seconds: float = 60) -> Any:
    deadline = time.monotonic() + seconds
    last: Any = None
    while time.monotonic() < deadline:
        try:
            if last := check():
                return last
        except (httpx.HTTPError, OSError) as exc:
            last = exc
        time.sleep(0.5)
    logs = sh("kubectl logs -n kubeiq-agent deploy/kubeiq-agent --tail=20", check=False)
    pytest.fail(f"Timed out waiting for {what} (last: {last})\nAgent log:\n{logs.stdout}")


class KubeiQ:
    """A KubeiQ server that knows no cluster, and can be restarted."""

    def __init__(self, home: Path) -> None:
        self.home = home
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            self.port: int = probe.getsockname()[1]
        self.http = httpx.Client(
            base_url=f"http://127.0.0.1:{self.port}/api/v1",
            headers={"Authorization": f"Bearer {MASTER_KEY}"},
            timeout=30,
        )
        self.process: subprocess.Popen[bytes] | None = None

    def start(self) -> None:
        env = {
            **{k: v for k, v in os.environ.items() if not k.startswith("KUBEIQ_")},
            "KUBEIQ_KUBECONFIG": str(self.home / "no-kubeconfig"),
            "KUBEIQ_DATA_DIR": str(self.home),
            "KUBEIQ_DATABASE_URL": f"sqlite+aiosqlite:///{self.home}/kubeiq.db",
            "KUBEIQ_MASTER_KEY": MASTER_KEY,
            "KUBEIQ_AGENT_IMAGE": IMAGE,
            "KUBEIQ_WATCH": "false",
        }
        args = ["-m", "uvicorn", "kubeiq.main:app", "--port", str(self.port)]
        args += ["--host", "0.0.0.0"]  # noqa: S104 - the proxy container must reach it
        with (self.home / "api.log").open("ab") as log:
            self.process = subprocess.Popen(  # noqa: S603 - our own server
                [sys.executable, *args], env=env, stdout=log, stderr=log
            )
        wait_for("the API", lambda: self.http.get("/auth/providers").status_code == 200)

    def stop(self) -> None:
        if self.process is not None:
            self.process.send_signal(signal.SIGTERM)
            self.process.wait(timeout=30)

    def get(self, path: str, **params: Any) -> Any:
        response = self.http.get(path, params=params)
        assert response.status_code == 200, f"{path}: {response.status_code} {response.text}"
        return response.json()

    def agent(self) -> dict[str, Any]:
        found: dict[str, Any] = self.get("/agent/clusters")[0]
        return found

    def wait_state(self, state: str, seconds: float = 60) -> dict[str, Any]:
        def there() -> dict[str, Any] | None:
            agent = self.agent()
            return agent if agent["state"] == state else None

        found: dict[str, Any] = wait_for(f"state {state}", there, seconds)
        return found

    def install(self, code: str) -> None:
        """What a user pastes, fetched and applied against the test cluster."""
        query = f"code={code}&url=http://{PROXY}&changes=true"
        manifest = self.home / "install.yaml"
        response = httpx.get(f"http://127.0.0.1:{self.port}/api/v1/agent/install.yaml?{query}")
        assert response.status_code == 200, response.text
        manifest.write_text(response.text)
        sh(f"kubectl apply -f {manifest}")


@pytest.fixture(scope="module")
def kubeiq(tmp_path_factory: pytest.TempPathFactory) -> Iterator[KubeiQ]:
    configuration = Configuration()
    k8s_config.load_kube_config(config_file=KUBECONFIG, client_configuration=configuration)
    if not any(f"//{host}" in configuration.host for host in LOCAL_HOSTS):
        pytest.fail(f"Refusing to run against {configuration.host}: use a kind cluster")
    server = KubeiQ(tmp_path_factory.mktemp("kubeiq"))
    # The Caddyfile that ships, on the cluster's Docker network, in front of the API on the host.
    caddyfile = server.home / "Caddyfile"
    shipped = (ROOT / "deploy" / "Caddyfile").read_text()
    caddyfile.write_text(shipped.replace("backend:8000", f"backend:{server.port}"))
    sh(f"docker rm -f {PROXY}", check=False)
    sh(
        f"docker run -d --name {PROXY} --network kind --add-host backend:host-gateway "
        f"-e KUBEIQ_SITE=:80 -v {caddyfile}:/etc/caddy/Caddyfile:ro caddy:2.10-alpine"
    )
    sh(f"kubectl apply -f - <<'EOF'\n{POD}\nEOF")
    server.start()
    try:
        yield server
    finally:
        server.stop()
        if os.environ.get("KUBEIQ_E2E_SHOW_LOG"):
            print((server.home / "api.log").read_text()[-6000:])
        sh(f"docker rm -f {PROXY}", check=False)
        sh(
            f"kubectl delete --ignore-not-found --wait=false ns/{DEMO} ns/kubeiq-agent "
            "clusterrolebinding/kubeiq-agent-readonly clusterrolebinding/kubeiq-agent-changes",
            check=False,
        )


def test_one_command_connects_a_cluster_kubeiq_cannot_reach(kubeiq: KubeiQ) -> None:
    project = kubeiq.http.post("/projects", json={"name": "Edge", "scopes": []}).json()
    created = kubeiq.http.post(
        "/agent/clusters", json={"name": "e2e", "project_id": project["id"]}
    ).json()
    assert kubeiq.agent()["state"] == "waiting"
    kubeiq.install(created["code"])
    agent = kubeiq.wait_state("connected", 90)
    assert [c["id"] for c in kubeiq.get("/clusters")] == [CLUSTER]
    wait_for("the agent's versions", lambda: kubeiq.agent()["kubernetes_version"])
    assert agent["revoked_at"] is None


def test_requests_work_and_secrets_stay_out_of_reach(kubeiq: KubeiQ) -> None:
    assert DEMO in str(kubeiq.get(f"/clusters/{CLUSTER}/namespaces"))
    sh(f"kubectl wait -n {DEMO} pod/ticker --for=condition=Ready --timeout=90s")
    query = {"cluster_id": CLUSTER, "namespace": DEMO, "version": "v1"}
    assert "ticker" in json.dumps(kubeiq.get("/manager/list", resource="pods", **query))
    secret = kubeiq.http.get(
        "/manager/object", params={**query, "resource": "secrets", "name": "private"}
    )
    assert "do-not-read-me" not in secret.text and "ZG8tbm90" not in secret.text


def test_many_requests_at_once(kubeiq: KubeiQ) -> None:
    def read(_: int) -> int:
        params = {"cluster_id": CLUSTER, "version": "v1", "resource": "pods"}
        return kubeiq.http.get("/manager/list", params=params).status_code

    with ThreadPoolExecutor(16) as pool:
        assert set(pool.map(read, range(64))) == {200}


def test_logs_come_through(kubeiq: KubeiQ) -> None:
    params = {"cluster_id": CLUSTER, "namespace": DEMO, "pod": "ticker"}
    assert "tick 0" in json.dumps(kubeiq.get("/manager/logs", **params))


def test_a_watch_reports_a_change_while_it_is_open(kubeiq: KubeiQ) -> None:
    params = {"cluster_id": CLUSTER, "namespace": DEMO, "version": "v1", "resource": "configmaps"}
    with kubeiq.http.stream("GET", "/manager/watch", params=params, timeout=40) as events:
        assert events.status_code == 200
        with ThreadPoolExecutor(1) as pool:
            pool.submit(lambda: (time.sleep(2), sh(f"kubectl create configmap seen -n {DEMO}")))
            deadline = time.monotonic() + 30
            for line in events.iter_lines():
                if line == "event: change":
                    return
                assert time.monotonic() < deadline, "the watch never reported the new object"
    pytest.fail("the watch ended without reporting the new object")


def test_the_terminal_works(kubeiq: KubeiQ) -> None:
    assert kubeiq.http.put("/settings/changes", json={"enabled": True}).status_code == 200
    origin = f"http://127.0.0.1:{kubeiq.port}"
    browser = httpx.Client(base_url=f"{origin}/api/v1", headers={"Origin": origin})
    signed_in = browser.post("/auth/login", json={"username": "admin", "password": MASTER_KEY})
    assert signed_in.status_code == 200, signed_in.text
    cookie = "; ".join(f"{k}={v}" for k, v in browser.cookies.items())

    async def run() -> str:
        url = (
            f"ws://127.0.0.1:{kubeiq.port}/api/v1/manager/exec"
            f"?cluster_id={CLUSTER}&namespace={DEMO}&pod=ticker&container=main"
        )
        seen = ""
        async with connect(url, additional_headers={"Cookie": cookie, "Origin": origin}) as ws:
            await ws.send(json.dumps({"type": "input", "data": "echo sum-$((40+2))\n"}))
            async with asyncio.timeout(20):
                while "sum-42" not in seen:
                    message = json.loads(await ws.recv())
                    assert message["type"] == "output", message
                    seen += message["data"]
        return seen

    assert "sum-42" in asyncio.run(run())


def test_the_agent_returns_after_kubeiq_restarts(kubeiq: KubeiQ) -> None:
    kubeiq.stop()
    kubeiq.start()
    # A restart must not read as "revoked": that would keep the agent away for minutes.
    kubeiq.wait_state("connected", 45)
    assert DEMO in str(kubeiq.get(f"/clusters/{CLUSTER}/namespaces"))


def test_the_agent_returns_after_its_pod_restarts(kubeiq: KubeiQ) -> None:
    before = kubeiq.agent()["connected_since"]
    sh("kubectl delete pod -n kubeiq-agent -l app.kubernetes.io/name=kubeiq-agent --wait=true")
    # The install code was used up: the new pod signs in with the token saved in its Secret.
    wait_for(
        "a new connection",
        lambda: (a := kubeiq.agent())["state"] == "connected" and a["connected_since"] != before,
        90,
    )
    assert DEMO in str(kubeiq.get(f"/clusters/{CLUSTER}/namespaces"))


def test_revoke_cuts_the_agent_off_and_a_new_command_brings_it_back(kubeiq: KubeiQ) -> None:
    assert kubeiq.http.post("/agent/clusters/e2e/revoke").json()["state"] == "revoked"
    refused = kubeiq.http.get(f"/clusters/{CLUSTER}/namespaces")
    assert refused.status_code >= 400 and "agent" in refused.text.lower()
    time.sleep(8)  # long enough for a reconnect, had the token still worked
    assert kubeiq.agent()["state"] == "revoked"

    kubeiq.install(kubeiq.http.post("/agent/clusters/e2e/code").json()["code"])
    # No pod restart: the kubelet refreshes the mounted Secret within about a minute and a half.
    kubeiq.wait_state("connected", 150)
    assert DEMO in str(kubeiq.get(f"/clusters/{CLUSTER}/namespaces"))
