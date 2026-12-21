"""A kubeconfig from outside must never run a command or read a file on the KubeiQ server."""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from kubernetes import client as k8s

from kubeiq.clusters.uploaded import UploadedKubeconfigSource
from kubeiq.settings import kubeconfigs
from tests.test_connect import hand_over, new_code

TEMPLATE = """
apiVersion: v1
kind: Config
current-context: staging
clusters:
  - name: staging
    cluster: {{server: "https://127.0.0.1:1", certificate-authority-data: "Zm9v"}}
contexts:
  - name: staging
    context: {{cluster: staging, user: admin}}
users:
  - name: admin
    user: {user}
"""


def with_user(user: str) -> str:
    return TEMPLATE.format(user=user)


def exec_user(marker: Path) -> str:
    return (
        "{exec: {apiVersion: client.authentication.k8s.io/v1beta1, command: touch, "
        f'args: ["{marker}"], interactiveMode: Never}}}}'
    )


def test_loading_a_kubeconfig_never_runs_its_login_command(tmp_path: Path) -> None:
    marker = tmp_path / "ran"
    config, _, _ = kubeconfigs.inspect(with_user(exec_user(marker)))
    client = UploadedKubeconfigSource().client_for(config, "staging")
    with pytest.raises(Exception):  # noqa: B017, PT011 - nothing listens on the address
        k8s.VersionApi(client).get_code(_request_timeout=1)
    assert not marker.exists()


def test_loading_a_kubeconfig_never_reads_a_file_it_names(tmp_path: Path) -> None:
    secret = tmp_path / "master-key"
    secret.write_text("the-master-key")
    config, _, _ = kubeconfigs.inspect(with_user(f'{{tokenFile: "{secret}"}}'))
    client = UploadedKubeconfigSource().client_for(config, "staging")
    assert "the-master-key" not in str(client.configuration.api_key)
    assert "the-master-key" not in str(client.default_headers)


@pytest.mark.parametrize(
    "user",
    [
        "{exec: {command: aws}}",
        "{auth-provider: {name: gcp}}",
        "{client-key: /etc/passwd, client-certificate: /etc/passwd}",
        "{tokenFile: /etc/passwd}",
    ],
)
def test_upload_and_connect_refuse_plugins_and_file_references(
    client: TestClient, user: str
) -> None:
    content = with_user(user)
    upload = client.post("/api/v1/settings/kubeconfigs", json={"name": "bad", "content": content})
    assert upload.status_code == 422
    assert client.get("/api/v1/settings/kubeconfigs").json() == []

    code = new_code(client)["code"]
    connect = hand_over(client, code, content)
    assert connect.status_code == 422
    assert client.get("/api/v1/settings/kubeconfigs").json() == []


def test_sanitize_keeps_embedded_credentials() -> None:
    config, _, _ = kubeconfigs.inspect(with_user('{token: "abc", exec: {command: aws}}'))
    [user] = kubeconfigs.sanitize(config)["users"]
    assert user["user"] == {"token": "abc"}
    assert "exec" in config["users"][0]["user"]  # the original is not changed
