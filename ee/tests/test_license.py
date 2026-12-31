"""Adding, using, ending and removing a license in a running KubeiQ."""

import asyncio
from datetime import date, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from tests.test_auth import _sign_in

from conftest import Clock, Start, Vendor
from kubeiq.auth import plan
from kubeiq.core import config
from kubeiq.core.config import Settings
from kubeiq.core.extensions import load_extensions
from kubeiq.db.session import get_sessionmaker
from kubeiq.settings import crypto, repository
from kubeiq_ee.licensing import keys, manager

LICENSE = "/api/v1/settings/license"


def usage(client: TestClient) -> Any:
    return client.get("/api/v1/plan").json()


def add(client: TestClient, key: str) -> None:
    response = client.put(LICENSE, json={"key": key})
    assert response.status_code == 200, response.text


def users(client: TestClient, *names: str) -> list[int]:
    return [client.post("/api/v1/users", json={"username": n}).status_code for n in names]


def projects(client: TestClient, *names: str) -> list[int]:
    return [client.post("/api/v1/projects", json={"name": n}).status_code for n in names]


def test_a_license_raises_the_limits_and_removing_it_brings_them_back(
    start: Start, vendor: Vendor
) -> None:
    kubeiq = start()
    assert usage(kubeiq)["plan"] == "Free" and usage(kubeiq)["accepts_keys"] is True
    assert users(kubeiq, "u1", "u2", "u3", "u4") == [201] * 4  # Free has no user limit
    assert projects(kubeiq, "One", "Two") == [201, 402]

    key = vendor.license()
    add(kubeiq, key)
    now = usage(kubeiq)
    assert now["plan"] == "Pro" and now["features"] == ["custom-roles", "sso"]
    assert now["users"] == {"used": 5, "max": None}  # never less than Free, whatever the key says
    assert now["projects"] == {"used": 1, "max": 2}
    assert now["clusters"] == {"used": 0, "max": None}
    assert now["pricing_url"] == ""
    assert now["license"] == {
        "state": "active",
        "source": "settings",
        "id": "lic_1",
        "customer": "Acme GmbH",
        "plan": "Pro",
        "issued": "2027-01-01",
        "expires": "2027-12-31",
        "grace_ends": "2028-01-14",
        "key_hint": key[-4:],
        "notice": None,
    }
    assert projects(kubeiq, "Two", "Three") == [201, 402]

    kubeiq = start()  # it is still there after a restart
    assert usage(kubeiq)["plan"] == "Pro"

    assert kubeiq.delete(LICENSE).status_code == 204
    now = usage(kubeiq)
    assert (now["plan"], now["license"]) == ("Free", None)
    assert now["projects"] == {"used": 2, "max": 1}  # nothing was removed
    assert kubeiq.delete(LICENSE).status_code == 404


def test_the_key_is_stored_encrypted_and_never_returned(start: Start, vendor: Vendor) -> None:
    kubeiq = start()
    key = vendor.license()
    add(kubeiq, key)
    middle = key.split(".")[2][:40]

    async def stored() -> dict[str, str]:
        async with get_sessionmaker()() as session:
            return await repository.get_value(session, repository.LICENSE_KEY) or {}

    saved = asyncio.run(stored())
    assert middle not in str(saved)
    assert crypto.decrypt(saved["key"]) == key
    assert middle not in kubeiq.get("/api/v1/plan").text
    assert middle not in kubeiq.get("/api/v1/audit").text
    refused = kubeiq.put(LICENSE, json={"key": [key]})
    assert refused.status_code == 422


def test_adding_and_removing_is_in_the_activity_log(start: Start, vendor: Vendor) -> None:
    kubeiq = start()
    assert kubeiq.put(LICENSE, json={"key": "nonsense"}).status_code == 422
    add(kubeiq, vendor.license())
    kubeiq.delete(LICENSE)
    events = [e for e in kubeiq.get("/api/v1/audit").json() if "license" in e["action"]]
    assert [(e["action"], e["ok"], e["target"]) for e in reversed(events)] == [
        ("settings.license.add", False, None),
        ("settings.license.add", True, "lic_1"),
        ("settings.license.remove", True, "lic_1"),
    ]
    assert events[1]["detail"] == "Pro for Acme GmbH, until 2027-12-31"


def test_only_admins_see_or_change_the_license(start: Start, vendor: Vendor) -> None:
    kubeiq = start()
    kubeiq.post("/api/v1/users", json={"username": "dev", "password": "dev-password"})
    dev = _sign_in(kubeiq, "dev", "dev-password")
    nobody = TestClient(kubeiq.app)
    for who, refused in ((dev, 403), (nobody, 401)):
        assert who.put(LICENSE, json={"key": vendor.license()}).status_code == refused
        assert who.delete(LICENSE).status_code == refused
        assert who.get("/api/v1/plan").status_code == refused
    assert usage(kubeiq)["plan"] == "Free"


def test_a_refused_key_leaves_the_license_in_use(start: Start, vendor: Vendor) -> None:
    kubeiq = start()
    add(kubeiq, vendor.license())
    good = vendor.license(customer="Other")
    for bad, message in (
        ("nonsense", "not a KubeiQ license key"),
        (good[:-6] + "AAAAAA", "signature does not match"),
        (Vendor().license(), "signature does not match"),
        (Vendor("k2").license(), "does not know (k2)"),
        (vendor.license(expires=date(2027, 5, 1)), "This license ended on 1 May 2027"),
    ):
        response = kubeiq.put(LICENSE, json={"key": bad})
        assert response.status_code == 422
        assert message in response.json()["detail"]
    assert "clock says 15 June 2027" in response.json()["detail"]
    assert usage(kubeiq)["license"]["customer"] == "Acme GmbH"


def test_after_the_end_date_and_the_grace_period_only_adding_stops(
    start: Start, vendor: Vendor, clock: Clock
) -> None:
    kubeiq = start()
    add(kubeiq, vendor.license(expires=date(2027, 6, 30)))
    kubeiq.post("/api/v1/users", json={"username": "last", "password": "dev-password"})
    assert users(kubeiq, "u2", "u3") == [201, 201]
    clusters = [{"cluster_id": c, "namespaces": []} for c in "abcdef"]
    member = next(u for u in kubeiq.get("/api/v1/users").json()["users"] if u["username"] == "last")
    body = {
        "name": "One",
        "scopes": clusters,
        "members": [{"user_id": member["id"], "role": "viewer"}],
    }
    project = kubeiq.post("/api/v1/projects", json=body).json()
    assert projects(kubeiq, "Two") == [201]

    clock.today = date(2027, 6, 30)  # the last day counts
    assert usage(kubeiq)["license"]["state"] == "active"

    clock.today = date(2027, 7, 14)  # the last day of the grace period, with no restart
    now = usage(kubeiq)
    assert now["plan"] == "Pro"
    assert now["license"]["state"] == "grace"
    assert "until 14 July 2027" in now["license"]["notice"]
    assert users(kubeiq, "u4") == [201]

    clock.today = date(2027, 7, 15)
    for restarted in (False, True):
        kubeiq = start() if restarted else kubeiq
        now = usage(kubeiq)
        assert now["plan"] == "Free" and now["features"] == []
        assert now["users"] == {"used": 5, "max": None}
        assert now["projects"] == {"used": 2, "max": 1}
        assert now["clusters"] == {"used": 6, "max": 5}
        assert now["license"]["state"] == "expired"
        assert "clock says 15 July 2027" in now["license"]["notice"]
        # Everyone still signs in and reaches the same clusters.
        me = _sign_in(kubeiq, "last", "dev-password").get("/api/v1/auth/me").json()
        assert [a["cluster_id"] for a in me["access"]] == list("abcdef")
        assert kubeiq.put(f"/api/v1/projects/{project['id']}", json=body).status_code == 200
        more = kubeiq.post("/api/v1/projects", json={"name": "Three"})
        assert more.status_code == 402
        assert "The Pro license ended on 30 June 2027" in more.json()["detail"]

    add(kubeiq, vendor.license(expires=date(2028, 6, 30)))  # renewed
    assert usage(kubeiq)["projects"] == {"used": 2, "max": 2}


def test_a_wrong_clock_is_named_and_fixes_itself(
    start: Start, vendor: Vendor, clock: Clock
) -> None:
    clock.today = date(1970, 1, 1)  # a server that lost its clock
    kubeiq = start()
    add(kubeiq, vendor.license())
    now = usage(kubeiq)
    assert now["plan"] == "Pro"  # the signature proves the license is real; the clock is wrong
    assert "clock says 1 January 1970" in now["license"]["notice"]

    clock.today = date(2099, 1, 1)  # far ahead: looks ended, and says which clock said so
    assert usage(kubeiq)["license"]["state"] == "expired"
    clock.today = date(2027, 6, 15)  # set right: nothing was remembered
    now = usage(kubeiq)
    assert (now["plan"], now["license"]["notice"]) == ("Pro", None)

    clock.today = date(2027, 1, 1) - timedelta(days=1)  # another time zone is not a problem
    assert usage(kubeiq)["license"]["notice"] is None


def test_admins_hear_about_the_end_two_weeks_before(
    start: Start, vendor: Vendor, clock: Clock
) -> None:
    kubeiq = start()
    add(kubeiq, vendor.license())  # a year, until 31 December 2027
    clock.today = date(2027, 12, 16)
    assert usage(kubeiq)["license"]["notice"] is None
    clock.today = date(2027, 12, 17)
    info = usage(kubeiq)["license"]
    assert info["state"] == "active"
    assert "ends on 31 December 2027" in info["notice"] and "14 January 2028" in info["notice"]

    monthly = vendor.license(issued=date(2027, 12, 1), expires=date(2027, 12, 31))
    add(kubeiq, monthly)  # a short one would say so most of the time
    assert usage(kubeiq)["license"]["notice"] is None


def test_a_license_never_gives_less_than_free(start: Start, vendor: Vendor) -> None:
    kubeiq = start()
    add(kubeiq, vendor.license(limits={"users": 1, "projects": 1, "clusters": 1}))
    now = usage(kubeiq)
    assert [now[k]["max"] for k in ("users", "projects", "clusters")] == [None, 1, 5]


def test_the_environment_holds_a_license_and_settings_wins(
    start: Start, vendor: Vendor, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("KUBEIQ_LICENSE_KEY", vendor.license(customer="From Env"))
    config.get_settings.cache_clear()
    kubeiq = start()
    info = usage(kubeiq)["license"]
    assert (info["customer"], info["source"]) == ("From Env", "environment")
    assert "KUBEIQ_LICENSE_KEY" in kubeiq.delete(LICENSE).json()["detail"]

    add(kubeiq, vendor.license())
    assert usage(kubeiq)["license"]["customer"] == "Acme GmbH"
    kubeiq.delete(LICENSE)
    assert usage(kubeiq)["license"]["customer"] == "From Env"


def test_on_kubeiq_cloud_the_plan_comes_from_us_alone(
    start: Start, vendor: Vendor, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Hosted (ADR 0085): the environment's license applies, and nobody changes it in Settings."""
    monkeypatch.setenv("KUBEIQ_HOSTED", "true")
    monkeypatch.setenv("KUBEIQ_SECRET_KEY", "a-test-encryption-key")
    monkeypatch.setenv("KUBEIQ_LICENSE_KEY", vendor.license(customer="Cloud Customer"))
    config.get_settings.cache_clear()
    crypto._fernet.cache_clear()
    kubeiq = start()
    now = usage(kubeiq)
    assert now["plan"] == "Pro"
    assert now["license"]["customer"] == "Cloud Customer"
    assert kubeiq.put(LICENSE, json={"key": vendor.license()}).status_code == 403
    assert kubeiq.delete(LICENSE).status_code == 403
    assert usage(kubeiq)["license"]["customer"] == "Cloud Customer"


def test_an_unusable_saved_key_does_not_stop_kubeiq(
    start: Start, vendor: Vendor, monkeypatch: pytest.MonkeyPatch
) -> None:
    kubeiq = start()
    add(kubeiq, vendor.license())
    monkeypatch.setenv("KUBEIQ_SECRET_KEY", "another secret")  # e.g. a restored database
    config.get_settings.cache_clear()
    crypto._fernet.cache_clear()
    kubeiq = start()
    now = usage(kubeiq)
    assert now["plan"] == "Free"
    assert now["license"]["state"] == "invalid"
    assert "cannot be decrypted" in now["license"]["notice"]
    assert kubeiq.delete(LICENSE).status_code == 204
    assert usage(kubeiq)["license"] is None


def test_a_reset_removes_the_license(start: Start, vendor: Vendor) -> None:
    kubeiq = start()
    add(kubeiq, vendor.license())
    kubeiq.post("/api/v1/settings/danger/reset", json={"confirm": "reset workspace"})
    assert usage(kubeiq)["license"] is None


def test_the_real_app_trusts_only_the_keys_in_the_code(client: TestClient, vendor: Vendor) -> None:
    """``client`` starts KubeiQ the way uvicorn does. A key from any other signer is refused, and
    nothing an operator can set reaches the list of trusted keys."""
    source = load_extensions().plan_source
    assert isinstance(source, manager.LicenseManager)
    assert source._trusted is keys.TRUSTED_KEYS
    refused = client.put(LICENSE, json={"key": vendor.license()})
    assert refused.status_code == 422
    assert client.get("/api/v1/plan").json()["accepts_keys"] is bool(keys.TRUSTED_KEYS)
    assert [f for f in Settings.model_fields if "license" in f] == ["license_key"]
    with pytest.raises(TypeError):
        keys.TRUSTED_KEYS["mine"] = "x"  # type: ignore[index]
    assert not plan.has_feature("sso")
