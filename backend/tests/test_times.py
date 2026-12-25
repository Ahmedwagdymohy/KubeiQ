"""Every time the API returns names its zone: a bare time is read as local time by browsers."""

import re
from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient
from sqlalchemy.dialects import sqlite

from kubeiq.db.models import UtcDateTime

BARE = re.compile(r'"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(\.\d+)?"')


def test_api_times_carry_a_zone(client: TestClient) -> None:
    client.post("/api/v1/users", json={"username": "dev", "password": "dev-password"})
    client.post("/api/v1/projects", json={"name": "Shop", "scopes": []})
    for path in ("/users", "/projects", "/audit", "/me/tokens"):
        response = client.get(f"/api/v1{path}")
        assert response.status_code == 200, path
        assert not BARE.search(response.text), f"{path} returns a time without a zone"
    assert "created_at" in client.get("/api/v1/audit").text


def test_times_from_another_zone_are_stored_as_utc() -> None:
    cairo = datetime(2026, 12, 25, 9, 0, tzinfo=timezone(timedelta(hours=2)))
    stored = UtcDateTime().process_bind_param(cairo, sqlite.dialect())
    assert stored is not None and stored.hour == 7
