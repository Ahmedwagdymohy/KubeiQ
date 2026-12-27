"""Settings: secrets are encrypted at rest, kubeconfigs work. The AI model: test_ai_connections."""

from fastapi.testclient import TestClient

from kubeiq.settings import crypto, kubeconfigs
from kubeiq.settings.providers import litellm_model

KUBECONFIG = """
apiVersion: v1
kind: Config
current-context: staging
clusters:
  - name: staging
    cluster: {server: "https://10.0.0.1:6443", certificate-authority-data: "Zm9v"}
contexts:
  - name: staging
    context: {cluster: staging, user: admin, namespace: shop}
users:
  - name: admin
    user: {token: "abc"}
"""


def test_secrets_are_encrypted_at_rest(client: TestClient) -> None:
    token = crypto.encrypt("sk-plain")
    assert "sk-plain" not in token
    assert crypto.decrypt(token) == "sk-plain"


def test_uploaded_kubeconfig_becomes_a_cluster(client: TestClient) -> None:
    created = client.post(
        "/api/v1/settings/kubeconfigs", json={"name": "staging", "content": KUBECONFIG}
    )
    assert created.status_code == 201
    assert created.json()["contexts"] == ["staging"]

    ids = [c["id"] for c in client.get("/api/v1/clusters", params={"all": True}).json()]
    assert "upload:staging/staging" in ids

    duplicate = client.post(
        "/api/v1/settings/kubeconfigs", json={"name": "staging", "content": KUBECONFIG}
    )
    assert duplicate.status_code == 409

    client.delete(f"/api/v1/settings/kubeconfigs/{created.json()['id']}")
    assert "upload:staging/staging" not in [c["id"] for c in client.get("/api/v1/clusters").json()]


def test_invalid_kubeconfig_is_rejected(client: TestClient) -> None:
    response = client.post(
        "/api/v1/settings/kubeconfigs", json={"name": "bad", "content": "kind: Pod\nname: x"}
    )
    assert response.status_code == 422


def test_kubeconfig_warnings_for_exec_login_and_file_references() -> None:
    content = KUBECONFIG.replace(
        'user: {token: "abc"}', "user: {exec: {command: aws}, client-key: /home/me/key.pem}"
    )
    _, _, warnings = kubeconfigs.inspect(content)
    assert any("'aws'" in w for w in warnings)
    assert any("--flatten" in w for w in warnings)


def test_provider_model_names() -> None:
    assert litellm_model("openai", "gpt-4.1") == "openai/gpt-4.1"
    assert litellm_model("openrouter", "anthropic/claude") == "openrouter/anthropic/claude"
    assert litellm_model("custom", "my-alias") == "openai/my-alias"
    assert litellm_model("openai", "openai/gpt-4.1") == "openai/gpt-4.1"
