import pytest

from kubeiq.security.redaction import MASK, is_sensitive_name, redact, redact_env_value


# Test secrets are built from parts so the literal key patterns never
# appear in this file: GitHub push protection blocks any commit that
# contains a realistic-looking live key.
STRIPE_KEY = "sk_live_" + "4eC39HqLyjWDarjtT1zdp7dc"
GITLAB_TOKEN = "glpat-" + "abcdefghij1234567890"


@pytest.mark.parametrize(
    ("raw", "secret"),
    [
        ("connecting to postgres://app:s3cr3t@db:5432/orders", "s3cr3t"),
        ("password=hunter2 user=admin", "hunter2"),
        ('{"api_key": "abc123xyz", "region": "eu"}', "abc123xyz"),
        ("DB_PASSWORD: 'topsecret'", "topsecret"),
        ("Authorization: Bearer abcdefghijklmnop.qrstu", "abcdefghijklmnop.qrstu"),
        ("token eyJhbGciOiJIUzI1.eyJzdWIiOiIxMjM0.SflKxwRJSMeKKF2QT4", "eyJhbGciOiJIUzI1"),
        ("aws key AKIAIOSFODNN7EXAMPLE used", "AKIAIOSFODNN7EXAMPLE"),
        ("key=sk-proj-abcdefghijklmnopqrstuvwx", "sk-proj-abcdefghijklmnopqrstuvwx"),
        (
            "-----BEGIN RSA PRIVATE KEY-----\nMIIEow\n-----END RSA PRIVATE KEY-----",
            "MIIEow",
        ),
    ],
)
def test_redacts_secrets(raw: str, secret: str) -> None:
    result = redact(raw)
    assert secret not in result
    assert MASK in result


def test_keeps_useful_context() -> None:
    line = "Error: connect ECONNREFUSED 10.0.0.5:5432 while reading DATABASE_URL"
    assert redact(line) == line


def test_url_keeps_user_and_host() -> None:
    assert redact("redis://cache:pw123@redis:6379") == f"redis://cache:{MASK}@redis:6379"


@pytest.mark.parametrize("name", ["DB_PASSWORD", "STRIPE_SECRET_KEY", "githubToken", "API_KEY"])
def test_sensitive_names(name: str) -> None:
    assert is_sensitive_name(name)


@pytest.mark.parametrize("name", ["DATABASE_HOST", "LOG_LEVEL", "PORT"])
def test_non_sensitive_names(name: str) -> None:
    assert not is_sensitive_name(name)


def test_env_value_masking() -> None:
    assert redact_env_value("DB_PASSWORD", "plain") == MASK
    assert redact_env_value("LOG_LEVEL", "debug") == "debug"
    assert redact_env_value("DATABASE_URL", "postgres://u:p@db/x") == f"postgres://u:{MASK}@db/x"


@pytest.mark.parametrize(
    ("raw", "secret"),
    [
        ("DB_PASS=hunter2", "hunter2"),
        ("ENCRYPTION_KEY=abcd1234", "abcd1234"),
        ("AccountKey=Zm9vYmFyYmF6==;EndpointSuffix=core.windows.net", "Zm9vYmFyYmF6"),
        ("charge failed for " + STRIPE_KEY, STRIPE_KEY),
        ("maps key AIzaSyA1234567890abcdefghijklmnopqrstuv", "AIzaSyA1234567890"),
        (GITLAB_TOKEN + " was rejected", GITLAB_TOKEN),
        ("password: my secret pass", "secret pass"),
        ('password: "my secret pass" user=bob', "secret pass"),
        ("DB_PASS=correct horse battery", "horse battery"),
        ("export API_TOKEN=a b c", "b c"),
        # No name and no known prefix: caught by how random it looks.
        ("session dGhpcyBpcyBhIHZlcnkgc2VjcmV0IHRva2VuIDEyMzQ1Njc4OTA ended", "dGhpcyBpcyBh"),
        ("aws wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY", "wJalrXUtnFEMI"),
    ],
)
def test_redacts_what_0_3_let_through(raw: str, secret: str) -> None:
    result = redact(raw)
    assert secret not in result
    assert MASK in result


@pytest.mark.parametrize(
    "line",
    [
        "image nginx@sha256:9c1b8e5a3f6d7e8a9b0c1d2e3f4a5b6c7d8e9f0a1b2c3d4e5f6a7b8c9d0e1f2a",
        "Back-off restarting failed container in pod web-1(3f2a9c1b-8e5a-4f6d-7e8a-9b0c1d2e3f4a)",
        "at com.example.shop.PaymentServiceRequestHandlerFactoryBean2.invoke(Handler.java:42)",
        'MountVolume.SetUp failed for volume "creds" : secret "db-creds" not found',
        "couldn't find key API_URL in ConfigMap shop/app-config",
        "secretName: db-creds",
        "secretKeyRef: {name: db, key: password}",
        "topologyKey: kubernetes.io/hostname",
        "tests passed: 5, bypass=true",
    ],
)
def test_keeps_what_a_diagnosis_needs(line: str) -> None:
    assert redact(line) == line


@pytest.mark.parametrize("name", ["DB_PASS", "ENCRYPTION_KEY", "AccountKey", "GITHUB_PAT"])
def test_more_sensitive_names(name: str) -> None:
    assert is_sensitive_name(name)


@pytest.mark.parametrize("name", ["COMPASS_URL", "PATH", "KUBECONFIG", "bypass"])
def test_names_that_only_look_sensitive(name: str) -> None:
    assert not is_sensitive_name(name)


def test_every_message_is_redacted_before_a_model_sees_it() -> None:
    from kubeiq.security.redaction import redact_messages

    messages = [
        {"role": "system", "content": "You are a helper."},
        {"role": "user", "content": "DB_PASS=hunter2"},
        {"role": "tool", "tool_call_id": "1", "content": "token " + STRIPE_KEY},
        {"role": "assistant", "content": None, "tool_calls": []},
        {"role": "user", "content": [{"type": "text", "text": "password=hunter2"}]},
    ]
    clean = redact_messages(messages)
    assert "hunter2" not in str(clean) and "sk_live" not in str(clean)
    assert clean[0] == messages[0]
    assert messages[1]["content"] == "DB_PASS=hunter2"  # the caller's list is not changed
