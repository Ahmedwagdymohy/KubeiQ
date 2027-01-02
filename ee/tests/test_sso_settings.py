"""Settings, Sign-In: who may change it, what it shows, and Test Connection."""

import json
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient
from tests.fake_oidc import CLIENT_SECRET, FakeOidc

from fake_certs import Certificate
from fake_ldap import BASE, SERVICE_DN, SERVICE_PASSWORD, FakeLdap
from kubeiq.auth.oauth import SignInError
from kubeiq.auth.oidc import outbound
from kubeiq.core import addresses
from office import ADDRESS, Office, db, oidc_settings, sign_in

SSO = "/api/v1/settings/sso"


@pytest.fixture
def ldap() -> Iterator[FakeLdap]:
    fake = FakeLdap()
    yield fake
    fake.close()


def ldap_settings(ldap: FakeLdap, **more: Any) -> dict[str, Any]:
    return {
        "host": "localhost",
        "port": ldap.port,
        "ca_certificate": ldap.certificate.pem,
        "bind_dn": SERVICE_DN,
        "bind_password": SERVICE_PASSWORD,
        "base_dn": BASE,
    } | more


def test_the_secret_is_write_only_and_encrypted(on: Office, idp: FakeOidc) -> None:
    shown = on.admin.get(SSO)
    found = shown.json()["providers"]["oidc"]
    assert found["secret_set"] is True and "client_secret" not in found
    assert CLIENT_SECRET not in shown.text
    assert found["redirect_uri"] == f"{ADDRESS}/api/v1/auth/sso/oidc/callback"

    from kubeiq.settings import repository

    stored = db(lambda session: repository.get_value(session, "sso_oidc"))
    assert stored and CLIENT_SECRET not in json.dumps(stored)

    # Left out, the saved one stays and still works.
    on.turn_on("oidc", **oidc_settings(idp, client_secret=None, label="Acme"))
    assert sign_in(on, idp)[1].headers["location"] == "/"


def test_a_saved_secret_does_not_go_to_a_new_address(on: Office, idp: FakeOidc) -> None:
    moved = oidc_settings(idp, client_secret=None, issuer="https://evil.example")
    refused = on.put("oidc", **moved)
    assert refused.status_code == 422 and "client secret" in refused.json()["detail"]
    tested = on.admin.post(f"{SSO}/oidc/test", json={"settings": moved | {"address": ADDRESS}})
    assert tested.json() == {"ok": False, "message": "Add the client secret first", "member_of": []}


def test_only_admins_in_person(on: Office, idp: FakeOidc) -> None:
    _, dev = on.local_user("dev")
    _, boss = on.local_user("boss", "admin")
    made = boss.post("/api/v1/me/tokens", json={"name": "script"})
    if made.status_code == 404:
        made = boss.post("/api/v1/tokens", json={"name": "script"})
    token = TestClient(on.admin.app, headers={"Authorization": f"Bearer {made.json()['token']}"})
    body = {"settings": oidc_settings(idp)}
    for client, code in ((on.browser(), 401), (dev, 403), (token, 403)):
        assert client.get(SSO).status_code == code
        assert client.put(f"{SSO}/oidc", json={}).status_code == code
        assert client.post(f"{SSO}/oidc/test", json=body).status_code == code
        assert client.post("/api/v1/me/sso/oidc/connect", json={}).status_code in (401, 403, 400)
    assert boss.get(SSO).status_code == 200


def test_it_needs_the_license(start: Any) -> None:
    free = start()
    assert free.get(SSO).json()["licensed"] is False
    refused = free.put(f"{SSO}/oidc", json={"enabled": True})
    assert refused.status_code == 402
    assert "Company sign-in is part of the Pro plan. Compare plans:" in refused.json()["detail"]
    assert free.get("/api/v1/auth/providers").json()["sso"] == []


def test_only_openid_connect_works_without_groups() -> None:
    """Without groups people are allowed by email, which only core's OpenID Connect does."""
    from kubeiq_ee.sso.config import Ldap, Oidc, Saml

    filled = {"address": "a", "entity_id": "b", "sso_url": "c", "certificate": "d"}
    assert "at least one group" in (Saml.model_construct(**filled, rules=[]).missing() or "")
    directory = {"host": "a", "bind_dn": "b", "bind_password": "c", "base_dn": "d"}
    assert "at least one group" in (Ldap.model_construct(**directory, rules=[]).missing() or "")
    client = {"address": "a", "issuer": "b", "client_id": "c", "client_secret": "d"}
    assert Oidc.model_construct(**client, rules=[]).missing() is None


@pytest.mark.parametrize(
    ("change", "why"),
    [
        ({"issuer": "http://idp.example"}, "https://"),
        ({"issuer": "https://user:pw@idp.example"}, "not a web address"),
        ({"address": "https://kubeiq.example/path"}, "without a path"),
        ({"address": "javascript:alert(1)"}, "without a path"),
        ({"issuer": ""}, "Add the issuer"),
        ({"rules": [{"group": "a", "role": "viewer"}]}, "Choose the project"),
        ({"rules": [{"group": "a", "role": "viewer", "project_id": "gone"}]}, "does not exist"),
        ({"rules": [{"group": " ", "role": "admin"}]}, "at least 1 character"),
        ({"rules": [{"group": "a", "role": "owner"}]}, "admin"),
        ({"ca_certificate": "hello"}, "BEGIN CERTIFICATE"),
        ({"recheck_hours": 0}, "recheck_hours"),
        ({"client_secret": "x" * 5000}, "4096"),
    ],
)
def test_values_that_cannot_work_are_refused(
    office: Office, idp: FakeOidc, change: dict[str, Any], why: str
) -> None:
    refused = office.put("oidc", **oidc_settings(idp) | change)
    assert refused.status_code == 422, refused.text
    assert why in refused.json()["detail"]
    assert "xxxx" not in refused.text


def test_changes_are_recorded_without_secrets(on: Office, idp: FakeOidc) -> None:
    rules = [on.rule("ops", "admin"), on.rule("devs", "editor", "Shop")]
    on.turn_on("oidc", **oidc_settings(idp, label="Acme", rules=rules))
    event = on.log("settings.sso")[0]
    assert (event["username"], event["target"]) == ("admin", "OpenID Connect")
    assert event["detail"] == (
        "on, changed label, client secret, groups ops: admin; devs: editor of Shop"
    )
    assert CLIENT_SECRET not in json.dumps(on.log("settings.sso"))


def test_oidc_connection(office: Office, idp: FakeOidc) -> None:
    def run(**change: Any) -> dict[str, Any]:
        body = {"settings": oidc_settings(idp, address=ADDRESS) | change}
        found: dict[str, Any] = office.admin.post(f"{SSO}/oidc/test", json=body).json()
        return found

    assert run()["ok"] is True
    idp.discovery = {"issuer": "https://other.example"}
    assert "another issuer" in run()["message"]
    gone = run(issuer="http://127.0.0.1:1")
    assert gone["ok"] is False and "Could not reach 127.0.0.1" in gone["message"]
    assert office.admin.get(SSO).json()["providers"]["oidc"]["issuer"] == ""  # only a test


def test_metadata_services_are_refused(
    office: Office, idp: FakeOidc, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = addresses.socket.getaddrinfo

    def resolve(host: Any, *args: Any, **kwargs: Any) -> Any:
        if host == "metadata.example":
            return [(2, 1, 6, "", ("169.254.169.254", 443))]
        return real(host, *args, **kwargs)  # the database is looked up with it too

    monkeypatch.setattr(addresses.socket, "getaddrinfo", resolve)
    settings = oidc_settings(idp, address=ADDRESS, issuer="https://metadata.example")
    tested = office.admin.post(f"{SSO}/oidc/test", json={"settings": settings}).json()
    assert "not an address an identity provider can be at" in tested["message"]
    directory = ldap_settings(FakeLdap(), host="metadata.example")
    tested = office.admin.post(f"{SSO}/ldap/test", json={"settings": directory}).json()
    assert "not an address an identity provider can be at" in tested["message"]


def test_ldap_connection(office: Office, ldap: FakeLdap) -> None:
    alice = ldap.person("alice", "secret", b"\x01" * 16)
    viewers = ldap.group("viewers", alice.dn)
    alice.attributes["memberOf"] = [viewers.encode()]

    def run(username: str = "", **change: Any) -> dict[str, Any]:
        rules = [office.rule(viewers, "viewer", "Shop")]
        body = {"settings": ldap_settings(ldap, rules=rules) | change, "username": username}
        found: dict[str, Any] = office.admin.post(f"{SSO}/ldap/test", json=body).json()
        return found

    assert run()["ok"] is True
    found = run("alice")
    assert "alice gets: viewer of Shop" in found["message"]
    assert found["member_of"] == [viewers]
    assert "in none of the listed groups" in run("alice", rules=[])["message"]
    assert "nobody named bob" in run("bob")["message"]
    assert "refused the service account" in run(bind_password="wrong")["message"]  # noqa: S106
    assert "search base does not exist" in run(base_dn="dc=nowhere")["message"]
    assert "certificate" in run(ca_certificate=Certificate().pem)["message"]
    assert "not trusted" in run(ca_certificate="")["message"]


def test_saml_connection(office: Office, monkeypatch: pytest.MonkeyPatch) -> None:
    asked: list[str] = []

    def answer(url: str, *_: Any) -> tuple[int, bytes]:
        asked.append(url)
        raise SignInError("unavailable", "Could not find idp.acme.test")

    monkeypatch.setattr(outbound, "request", answer)
    good, ended = Certificate("idp"), Certificate("idp", days=1, ago=9)

    def run(certificate: str) -> dict[str, Any]:
        settings = {
            "address": ADDRESS,
            "entity_id": "https://idp.acme.test",
            "sso_url": "https://idp.acme.test/sso",
            "certificate": certificate,
        }
        found: dict[str, Any] = office.admin.post(
            f"{SSO}/saml/test", json={"settings": settings}
        ).json()
        return found

    assert run(ended.pem)["message"] == "The signing certificate has ended"
    found = run(ended.pem + good.pem)  # the browser goes there, not this server
    assert found["ok"] is True and "browsers must" in found["message"]
    assert asked == ["https://idp.acme.test/sso"]
