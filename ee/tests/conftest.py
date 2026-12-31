"""License tests sign with keys made for the test and pass them in; nothing trusts them after."""

import base64
import sys
from collections.abc import Callable, Iterator
from datetime import date
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi.testclient import TestClient

# The backend's shared fixtures. Importing them first also points KubeiQ at a scratch database.
from tests.conftest import (  # noqa: F401
    AUTH,
    _fresh_master_key,
    _scratch_database,
    client,
)

from kubeiq.api.v1 import oidc as oidc_api
from kubeiq.auth import deps, plan, providers
from kubeiq.auth.oidc import protocol
from kubeiq.core.extensions import Extensions
from kubeiq.main import create_app
from kubeiq_ee import roles, sso
from kubeiq_ee.licensing.api import build_router
from kubeiq_ee.licensing.manager import LicenseManager
from kubeiq_ee.licensing.token import License, encode

if TYPE_CHECKING:
    from tests.fake_oidc import FakeOidc

    from office import Office

KEY_ID = "test-1"
TODAY = date(2027, 6, 15)

assert Path(sys.modules["kubeiq_ee"].__file__ or "").parts[-4:-2] == ("ee", "src")


class Vendor:
    """Signs licenses, like ee/tools/license_tool.py does for real."""

    def __init__(self, key_id: str = KEY_ID) -> None:
        self.key_id = key_id
        self.private = Ed25519PrivateKey.generate()
        public = self.private.public_key().public_bytes_raw()
        self.trusted = {key_id: base64.b64encode(public).decode()}

    def license(self, **change: Any) -> str:
        fields: dict[str, Any] = {
            "id": "lic_1",
            "customer": "Acme GmbH",
            "plan": "pro",
            "limits": {"users": 5, "projects": 2, "clusters": None},
            "features": ["custom-roles"],
            "issued": date(2027, 1, 1),
            "expires": date(2027, 12, 31),
        }
        return encode(License.model_validate(fields | change), self.key_id, self.private.sign)


class Clock:
    def __init__(self) -> None:
        self.today = TODAY

    def __call__(self) -> date:
        return self.today


@pytest.fixture(autouse=True)
def _no_attempts_yet() -> None:
    for counter in (deps.throttle, deps.password_checks, oidc_api.stray, oidc_api.callers):
        counter._failures.clear()
    protocol._cache.clear()


@pytest.fixture
def vendor() -> Vendor:
    return Vendor()


@pytest.fixture
def clock() -> Clock:
    return Clock()


Start = Callable[[], TestClient]


@pytest.fixture
def start(
    client: TestClient,  # noqa: F811 - the backend fixture: a fresh database and settings
    vendor: Vendor,
    clock: Clock,
) -> Iterator[Start]:
    """Starts KubeiQ trusting the test vendor; call it again for a restart on the same data."""
    running: list[TestClient] = []

    def run() -> TestClient:
        while running:
            running.pop().__exit__(None, None, None)
        manager = LicenseManager(vendor.trusted, today=clock)
        extensions = Extensions(plan_source=manager, routers=[build_router(manager)])
        sso.register(extensions)
        roles.register(extensions)
        app = create_app(extensions=extensions)
        running.append(TestClient(app, headers=AUTH).__enter__())
        return running[0]

    yield run
    for one in running:
        one.__exit__(None, None, None)
    plan.use(None)
    providers.use(None)


@pytest.fixture
def office(start: Start, vendor: Vendor, clock: Clock) -> "Office":
    from office import Office

    return Office(start, vendor, clock)


@pytest.fixture
def idp() -> Iterator["FakeOidc"]:
    from tests.fake_oidc import FakeOidc

    fake = FakeOidc()
    yield fake
    fake.close()


@pytest.fixture
def on(office: "Office", idp: "FakeOidc") -> "Office":
    """OpenID Connect is set up. The SAML and LDAP tests have their own of these."""
    from office import oidc_settings

    office.turn_on("oidc", **oidc_settings(idp))
    return office
