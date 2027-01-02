"""Shared test setup: every API call signs in with a fixed master key."""

import asyncio
import os
from collections import Counter
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from kubeiq.auth import master
from kubeiq.clusters import registry as registry_module
from kubeiq.core import config
from kubeiq.db import session as db_session
from kubeiq.db.migrate import upgrade_database
from kubeiq.main import create_app
from kubeiq.settings import crypto
from kubeiq.tunnel import hub as hub_module
from tests.database import database_url

MASTER_KEY = os.environ["KUBEIQ_MASTER_KEY"]  # set in tests/__init__.py
AUTH = {"Authorization": f"Bearer {MASTER_KEY}"}


def part_of(files: list[str], parts: int) -> dict[str, int]:
    """Which part (from 1) runs each file: largest first, always to the part with the least."""
    load = [0] * parts
    chosen: dict[str, int] = {}
    for name, tests in sorted(Counter(files).items(), key=lambda f: (-f[1], f[0])):
        least = load.index(min(load))
        load[least] += tests
        chosen[name] = least + 1
    return chosen


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption("--part", metavar="N/M", help="run part N of M; together they are the suite")


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    if not (wanted := config.getoption("--part")):
        return
    part, parts = (int(n) for n in wanted.split("/"))
    if not 1 <= part <= parts:
        raise pytest.UsageError("--part is N/M with N from 1 to M")
    chosen = part_of([item.nodeid.split("::")[0] for item in items], parts)
    others = [i for i in items if chosen[i.nodeid.split("::")[0]] != part]
    items[:] = [i for i in items if chosen[i.nodeid.split("::")[0]] == part]
    config.hook.pytest_deselected(items=others)


@pytest.fixture(scope="session", autouse=True)
def _scratch_database() -> None:
    """The shared scratch database (tests/__init__.py) gets the schema once per run."""
    asyncio.run(upgrade_database())


@pytest.fixture(autouse=True)
def _fresh_master_key() -> Iterator[None]:
    master.master_key.cache_clear()
    yield
    master.master_key.cache_clear()


@pytest.fixture
def client(  # an app with a real registry and a temporary database
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[TestClient]:
    monkeypatch.setenv("KUBEIQ_DATABASE_URL", database_url(tmp_path / "test.db"))
    monkeypatch.setenv("KUBEIQ_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("KUBEIQ_LLM_MODEL", "openai/env-model")
    monkeypatch.setenv("KUBEIQ_KUBECONFIG", str(tmp_path / "missing-kubeconfig"))
    caches = (
        config.get_settings,
        db_session.get_engine,
        db_session.get_sessionmaker,
        registry_module.get_registry,
        registry_module.get_local_source,
        registry_module.get_uploaded_source,
        registry_module.get_token_source,
        registry_module.get_agent_source,
        hub_module.get_hub,
        registry_module.get_in_cluster_source,
        crypto._fernet,
    )
    for fn in caches:
        fn.cache_clear()
    with TestClient(create_app(), headers=AUTH) as test_client:
        yield test_client
    for fn in caches:
        fn.cache_clear()


def kubeiq_lives_in(monkeypatch: pytest.MonkeyPatch, namespace: str) -> None:
    """From here on in a test, KubeiQ's own pod runs in ``namespace`` of every cluster it is
    asked about (clusters/home.py): no change reaches that namespace through KubeiQ."""
    from kubeiq.clusters import home

    monkeypatch.setenv("KUBEIQ_POD_NAMESPACE", namespace)
    monkeypatch.setenv("KUBEIQ_POD_NAME", "kubeiq-0")
    monkeypatch.setattr(home, "_lives_in", lambda api, where: True)
    home.forget()
