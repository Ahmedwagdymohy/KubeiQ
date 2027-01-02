"""Compliance evidence packs (ADR 0075): a mapping to evidence, never a verdict."""

import asyncio
import hashlib
import io
import json
import zipfile
from datetime import UTC, datetime, timedelta

from fastapi.testclient import TestClient
from tests.conftest import AUTH
from tests.test_auth import _sign_in

from conftest import Clock, Vendor
from kubeiq.core.extensions import Extensions
from kubeiq.db.models import Investigation, SecurityScan, SupplyCheck
from kubeiq.db.session import get_sessionmaker
from kubeiq.main import create_app
from kubeiq_ee import evidence
from kubeiq_ee.evidence import collect, mapping, pack
from kubeiq_ee.licensing.api import build_router
from kubeiq_ee.licensing.manager import LicenseManager

API = "/api/v1/compliance/evidence"


def _app(vendor: Vendor, clock: Clock, features: list[str], plan: str = "enterprise") -> TestClient:
    manager = LicenseManager(vendor.trusted, today=clock)
    extensions = Extensions(plan_source=manager, routers=[build_router(manager)])
    evidence.register(extensions)
    client = TestClient(create_app(extensions=extensions), headers=AUTH).__enter__()
    key = vendor.license(plan=plan, features=features)
    assert client.put("/api/v1/settings/license", json={"key": key}).status_code == 200
    return client


def _fill() -> None:
    async def run() -> None:
        async with get_sessionmaker()() as session:
            now = datetime.now(UTC)
            session.add(
                SecurityScan(
                    cluster_id="prod",
                    status="completed",
                    started_by="admin",
                    started_at=now - timedelta(hours=2),
                    finished_at=now - timedelta(hours=1),
                    summary={
                        "vulnerabilities": {"critical": 2, "high": 5, "medium": 1, "low": 0},
                        "findings": {"critical": 0, "high": 3, "medium": 4, "low": 9},
                        "fixable": 6,
                        "images": 12,
                        "tools": [{"tool": "trivy", "version": "0.75.0"}],
                        "refused": {"Secrets": 4},
                        "rules": [{"kind": "K8sRequiredLabels", "name": "team", "action": "deny"}],
                    },
                )
            )
            session.add(
                Investigation(
                    cluster_id="prod",
                    namespace="shop",
                    status="completed",
                    healthy=False,
                    severity="high",
                    summary="=cmd: the database password=hunter2hunter2 was rejected",
                )
            )
            session.add(SupplyCheck(cluster_id="prod", image="ghcr.io/a/b:1", state="verified"))
            await session.commit()

    asyncio.run(run())


def test_every_requirement_names_sources_that_exist() -> None:
    assert {r.framework for r in mapping.REQUIREMENTS} == set(mapping.FRAMEWORKS)
    seen = {(r.framework, r.article) for r in mapping.REQUIREMENTS}
    assert len(seen) == len(mapping.REQUIREMENTS)
    # The mapping of the roadmap's research: these articles are there.
    for framework, article in [
        ("nis2", "Art. 21(2)(b)"),
        ("nis2", "Art. 21(2)(d)"),
        ("nis2", "Art. 21(2)(e)"),
        ("nis2", "Art. 21(2)(f)"),
        ("nis2", "Art. 21(2)(i)"),
        ("nis2", "Art. 21(2)(j)"),
        ("nis2", "Art. 23"),
        ("dora", "Art. 8"),
        ("dora", "Art. 9"),
        ("dora", "Art. 10"),
        ("dora", "Art. 17"),
        ("dora", "Art. 19"),
        ("dora", "Art. 28"),
        ("cra", "Art. 14"),
    ]:
        assert (framework, article) in seen
    assert "not legal advice" in mapping.DISCLAIMER


def test_the_pack_holds_the_evidence_and_says_what_it_is(
    client: TestClient, vendor: Vendor, clock: Clock
) -> None:
    app = _app(vendor, clock, ["evidence-packs"])
    try:
        _fill()
        seen = app.get(API).json()
        assert seen["licensed"] is True and "not legal advice" in seen["disclaimer"]
        nis2 = next(f for f in seen["frameworks"] if f["id"] == "nis2")
        by_article = {r["article"]: r for r in nis2["requirements"]}
        assert by_article["Art. 23"]["coverage"] == "evidence"
        assert by_article["Art. 21(2)(d)"]["coverage"] == "evidence"

        answer = app.get(f"{API}/export", params={"framework": "nis2", "days": 30})
        assert answer.status_code == 200 and answer.headers["content-type"] == "application/zip"
        files = zipfile.ZipFile(io.BytesIO(answer.content))
        names = set(files.namelist())
        assert {"summary.md", "evidence.json", "mapping.csv", "MANIFEST.sha256"} <= names
        assert {"vulnerabilities.csv", "incidents.csv", "supply-chain.csv"} <= names
        text = files.read("summary.md").decode()
        assert text.index("not legal advice") < text.index("## Art. 21(2)(b)")
        assert "Not covered:" in text and "compliant" not in text.lower().replace("compliance", "")
        # Every file is in the manifest with its digest.
        for line in files.read("MANIFEST.sha256").decode().splitlines():
            digest, name = line.split("  ")
            assert hashlib.sha256(files.read(name)).hexdigest() == digest
        data = json.loads(files.read("evidence.json"))
        assert data["framework"] == "nis2" and data["generated_by"] == "admin"
        vulnerabilities = files.read("vulnerabilities.csv").decode()
        assert "prod" in vulnerabilities and ",2,5,1,0," in vulnerabilities
        # Secrets are masked and a spreadsheet will not run a cell.
        incidents = files.read("incidents.csv").decode()
        assert "hunter2" not in incidents and "'=cmd" in incidents

        actions = [e["action"] for e in app.get("/api/v1/audit").json()]
        assert "compliance.evidence.export" in actions
        assert app.get(f"{API}/export", params={"framework": "soc2"}).status_code == 422
    finally:
        app.__exit__(None, None, None)


def test_without_the_feature_you_can_look_but_not_export(
    client: TestClient, vendor: Vendor, clock: Clock
) -> None:
    app = _app(vendor, clock, [], plan="pro")  # evidence packs come with Enterprise
    try:
        seen = app.get(API).json()
        assert seen["licensed"] is False and len(seen["frameworks"]) == 3
        refused = app.get(f"{API}/export", params={"framework": "dora"})
        assert refused.status_code == 402 and "Evidence packs" in refused.json()["detail"]
        app.post("/api/v1/users", json={"username": "ed", "password": "ed-password-1"})
        ed = _sign_in(app, "ed", "ed-password-1")
        assert ed.get(API).status_code == 403  # admins only
    finally:
        app.__exit__(None, None, None)


def test_coverage_never_claims_more_than_it_has() -> None:
    def block(found: bool) -> collect.Evidence:
        return collect.Evidence(source="activity", title="t", found=found, summary="s", how="h")

    assert pack.coverage([block(True), block(True)]) == "evidence"
    assert pack.coverage([block(True), block(False)]) == "partial"
    assert pack.coverage([block(False)]) == "none"


def test_the_core_runs_without_it(client: TestClient) -> None:
    with TestClient(create_app(extensions=Extensions()), headers=AUTH) as core:
        assert core.get(API).status_code == 404
