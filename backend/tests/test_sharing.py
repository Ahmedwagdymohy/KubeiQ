"""Public links to a report (ADR 0029): what leaves and what does not, who may make one, every way
a link stops working, and that nothing else opens without signing in."""

import asyncio
import json
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, update

from kubeiq.agent.evidence import EvidenceItem
from kubeiq.db.models import IncidentMemory, ReportShare, User
from kubeiq.db.session import get_sessionmaker
from kubeiq.security.redaction import redact
from kubeiq.sharing import service
from kubeiq.sharing.snapshot import cluster_name, scrub
from tests.test_api_tokens import member, new_token, sign_in, with_token
from tests.test_reports import investigated
from tests.test_watch import CLUSTER, NOW, diagnosis, project, sync
from tests.test_watch import report as found

OPEN = "/api/v1/shared-report"
DEAD = {"detail": "This link does not work"}


@pytest.fixture(autouse=True)
def _fresh_limits() -> Iterator[None]:
    service.opens._minute = -1
    yield
    service.opens._minute = -1


def allow(client: TestClient, enabled: bool = True) -> None:
    response = client.put("/api/v1/settings/sharing", json={"enabled": enabled})
    assert response.status_code == 200, response.text


def share(client: TestClient, investigation: str, **body: Any) -> dict[str, Any]:
    response = client.post(f"/api/v1/investigations/{investigation}/shares", json=body)
    assert response.status_code == 201, response.text
    return dict(response.json())


def stranger(client: TestClient) -> TestClient:
    return TestClient(client.app)


def opened(client: TestClient, token: str) -> Any:
    return stranger(client).post(OPEN, json={"token": token})


def rows() -> list[ReportShare]:
    async def run() -> list[ReportShare]:
        async with get_sessionmaker()() as session:
            return list((await session.scalars(select(ReportShare))).all())

    return asyncio.run(run())


def expire(share_id: str) -> None:
    async def run() -> None:
        async with get_sessionmaker()() as session:
            past = datetime.now(UTC) - timedelta(seconds=1)
            statement = update(ReportShare).where(ReportShare.id == share_id)
            await session.execute(statement.values(expires_at=past))
            await session.commit()

    asyncio.run(run())


def audited(client: TestClient, action: str) -> list[dict[str, Any]]:
    events = client.get("/api/v1/audit", params={"limit": 200}).json()
    return [e for e in events if e["action"] == action]


# --- Making and opening one ------------------------------------------------------------------


def test_links_are_off_until_an_admin_allows_them(client: TestClient) -> None:
    project(client)
    scan = investigated(diagnosis())
    response = client.post(f"/api/v1/investigations/{scan}/shares", json={})
    assert response.status_code == 409 and "off" in response.json()["detail"]
    assert client.get("/api/v1/shares").json() == {"enabled": False, "items": []}
    member(client, "vera", [], role="editor")
    vera = sign_in(client, "vera", "vera-password")
    assert vera.get("/api/v1/settings/sharing").status_code == 403
    assert vera.put("/api/v1/settings/sharing", json={"enabled": True}).status_code == 403


def test_a_link_opens_without_signing_in(client: TestClient) -> None:
    project(client)
    allow(client)
    sync(found(diagnosis()))
    scan = investigated(diagnosis())
    made = share(client, scan, days=1)
    assert made["token"].startswith("kiqshr_") and len(made["token"]) == 50
    left = datetime.fromisoformat(made["expires_at"]) - datetime.now(UTC)
    assert timedelta(hours=23) < left <= timedelta(days=1)

    response = opened(client, made["token"])
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["title"] == "Incident Report: staging"
    (issue,) = body["issues"]
    assert issue["root_cause"] == "Environment variable DATABASE_URL is missing"
    assert issue["since"] == "21 Dec 2026, 09:14 UTC"
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["referrer-policy"] == "no-referrer"
    assert "noindex" in response.headers["x-robots-tag"]
    assert "set-cookie" not in response.headers

    # Only the hash is kept, and the list never shows the token again.
    (row,) = rows()
    assert made["token"] not in json.dumps([row.token_hash, row.report, row.title])
    (listed,) = client.get("/api/v1/shares").json()["items"]
    assert "token" not in listed and listed["works"] and listed["last_opened_at"]
    assert redact(f"see {made['token']}") == "see [REDACTED]"


def test_a_link_to_one_issue_holds_that_issue(client: TestClient) -> None:
    project(client)
    allow(client)
    scan = investigated(diagnosis(), diagnosis("Deployment/shop/web", root_cause="Wrong port"))
    made = share(client, scan, incident_id="Deployment/shop/web")
    text = opened(client, made["token"]).text
    assert "Wrong port" in text and "payment" not in text
    missing = client.post(f"/api/v1/investigations/{scan}/shares", json={"incident_id": "nope"})
    assert missing.status_code == 404


@pytest.mark.parametrize("days", [0, 2, 31, 365, None, -1])
def test_every_link_expires_within_the_limit(client: TestClient, days: Any) -> None:
    project(client)
    allow(client)
    scan = investigated(diagnosis())
    response = client.post(f"/api/v1/investigations/{scan}/shares", json={"days": days})
    assert response.status_code == 422


def test_it_is_a_copy_and_not_a_view(client: TestClient) -> None:
    project(client)
    allow(client)
    sync(found(diagnosis()))
    scan = investigated(diagnosis())
    token = share(client, scan)["token"]
    before = opened(client, token).json()
    sync(found(), minutes=48)  # resolved since
    client.put(
        "/api/v1/settings/clusters/meta",
        json={"cluster_id": CLUSTER, "display_name": "renamed", "labels": []},
    )
    assert opened(client, token).json() == before


# --- What does not leave ---------------------------------------------------------------------


def test_what_a_stranger_does_not_get(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    project(client)
    allow(client)
    proof = [
        EvidenceItem(
            kind="log",
            ref="Pod/shop/payment-1",
            title="Log of container app",
            text="dial tcp 10.4.0.12:5432 as jane.doe@example.com password=hunter22",
        ),
        EvidenceItem(
            kind="event",
            ref="Pod/other-team/billing-1",
            title="Event Failed",
            text='User "jane" cannot get secrets at https://ABC.gr7.us-east-1.eks.amazonaws.com',
        ),
    ]
    broken = diagnosis(
        proof=proof,
        verify=["kubectl rollout status deployment/payment -n shop"],
        explanation="It cannot reach fd00:10:96::a or ip-10-4-0-12.ec2.internal at 09:14:33.",
    )
    sync(found(broken))
    sync(found(), minutes=1)

    async def remembered() -> None:
        async with get_sessionmaker()() as session:
            session.add(
                IncidentMemory(
                    cluster_id=CLUSTER,
                    namespace="shop",
                    workload=broken.workload,
                    signature="s",
                    pattern="p",
                    type="CrashLoopBackOff",
                    reason="",
                    incident_id="i",
                    started_at=NOW - timedelta(days=2),
                    resolved_at=NOW - timedelta(days=1),
                    outcome="unknown",
                    note="Ask Omar on the platform team",
                    note_by="omar",
                )
            )
            await session.commit()

    asyncio.run(remembered())
    monkeypatch.setenv("KUBEIQ_APP_URL", "https://kubeiq.internal.example.com")
    from kubeiq.memory.signature import Signature

    broken.signature = Signature(id="s", pattern="p", type="CrashLoopBackOff", reason="")
    scan = investigated(broken)
    # The person who shares it does see these.
    mine = client.get(f"/api/v1/investigations/{scan}/report").text
    assert "Omar" in mine and "kubectl" in mine and "10.4.0.12" in mine

    text = opened(client, share(client, scan)["token"]).text
    for secret in (
        "Omar",
        "omar",
        "kubectl",
        "10.4.0.12",
        "10-4-0-12",
        "fd00:",
        "jane",
        "hunter22",
        "amazonaws",
        "kubeiq.internal",
        "admin",
        scan,
        CLUSTER,
    ):
        assert secret not in text, secret
    assert "dial tcp [address]:5432 as [name]" in text and "09:14:33" in text


def test_scrubbing_leaves_what_the_report_is_about() -> None:
    kept = [
        "Image shop/app:1.2.3.4 not found in the registry",
        "started at 12:30:45",
        "connection to payments-db.shop.svc.cluster.local:5432 refused",
        'User "system:serviceaccount:shop:web" cannot list pods',
        "std::bad_alloc in Foo::bar",
        "version 1.27.3",
    ]
    for text in kept:
        assert scrub(text) == text
    assert scrub("x:10.0.0.5 and [::1]:80") == "x:[address] and [[address]]:80"
    server = "https://k8s.corp.example.com:6443"
    assert (
        scrub("Get https://K8s.corp.example.com:6443/api", server)
        == "Get https://[address]:6443/api"
    )
    assert scrub("prod-1.privatelink.westeurope.azmk8s.io") == "[address]"


@pytest.mark.parametrize(
    ("name", "shown"),
    [
        ("arn:aws:eks:us-east-1:123456789012:cluster/prod", "prod"),
        ("gke_my-project_europe-west1_prod_eu", "prod_eu"),
        ("jane@prod", "prod"),
        ("staging/staging", "staging"),
        ("kind-dev", "kind-dev"),
    ],
)
def test_a_cluster_name_loses_accounts_and_users(name: str, shown: str) -> None:
    assert cluster_name(name) == shown


def test_markup_in_the_cluster_is_carried_as_text(client: TestClient) -> None:
    """The page renders every field as text; the API must not answer with anything but JSON."""
    project(client)
    allow(client)
    evil = "<script>alert(1)</script> [x](javascript:alert(1))"
    scan = investigated(diagnosis(root_cause=evil))
    response = opened(client, share(client, scan)["token"])
    assert response.headers["content-type"] == "application/json"
    assert response.json()["issues"][0]["root_cause"] == evil


def test_a_large_report_is_cut_and_says_so(client: TestClient) -> None:
    project(client)
    allow(client)
    many = [diagnosis(f"Deployment/shop/app-{n}", explanation="x" * 9000) for n in range(60)]
    body = opened(client, share(client, investigated(*many))["token"]).json()
    assert len(body["issues"]) == 50 and body["left_out"] == 10
    assert len(body["issues"][0]["explanation"]) == 4000


# --- Who may share what ----------------------------------------------------------------------


def test_a_viewer_may_share_what_they_may_read(client: TestClient) -> None:
    member(client, "vera", ["shop"])
    allow(client)
    vera = sign_in(client, "vera", "vera-password")
    mine = investigated(diagnosis(), namespace="shop")
    assert opened(client, share(vera, mine)["token"]).status_code == 200
    for hidden in (investigated(diagnosis()), investigated(diagnosis(), namespace="billing")):
        response = vera.post(f"/api/v1/investigations/{hidden}/shares", json={})
        assert response.status_code == 404
    assert vera.post("/api/v1/investigations/nope/shares", json={}).status_code == 404
    assert (
        stranger(client).post(f"/api/v1/investigations/{mine}/shares", json={}).status_code == 401
    )


def test_other_namespaces_do_not_travel_with_a_scan(client: TestClient) -> None:
    """A scan of one namespace can point at things outside it."""
    member(client, "vera", ["shop"])
    allow(client)
    vera = sign_in(client, "vera", "vera-password")
    outside = EvidenceItem(kind="spec", ref="Service/billing/ledger", title="t", text="ledger-x")
    scan = investigated(
        diagnosis(affected=["Pod/shop/payment-1", "Pod/billing/ledger-1"], proof=[outside]),
        diagnosis("Deployment/billing/ledger"),
        diagnosis("Node/worker-7"),
        namespace="shop",
    )
    body = opened(client, share(vera, scan)["token"])
    assert "ledger" not in body.text and "worker-7" not in body.text
    assert body.json()["issues"][0]["affected"] == ["Pod/shop/payment-1"]
    assert body.json()["summary"].startswith("1 issue found")
    response = vera.post(
        f"/api/v1/investigations/{scan}/shares", json={"incident_id": "Deployment/billing/ledger"}
    )
    assert response.status_code == 404


def test_people_see_and_revoke_their_own_links(client: TestClient) -> None:
    members = [member(client, name, ["shop"]) for name in ("vera", "omar")]
    (shop,) = client.get("/api/v1/projects").json()
    body = {
        "name": "Shop",
        "scopes": [{"cluster_id": CLUSTER, "namespaces": ["shop"]}],
        "members": [{"user_id": m, "role": "viewer"} for m in members],
    }
    client.put(f"/api/v1/projects/{shop['id']}", json=body)
    allow(client)
    vera = sign_in(client, "vera", "vera-password")
    omar = sign_in(client, "omar", "omar-password")
    scan = investigated(diagnosis(), namespace="shop")
    first, second = share(vera, scan), share(vera, scan)
    assert {s["id"] for s in vera.get("/api/v1/shares").json()["items"]} == {
        first["id"],
        second["id"],
    }
    assert omar.get("/api/v1/shares").json()["items"] == []
    assert omar.delete(f"/api/v1/shares/{first['id']}").status_code == 404
    assert opened(client, first["token"]).status_code == 200

    assert vera.delete(f"/api/v1/shares/{first['id']}").status_code == 204
    assert opened(client, first["token"]).json() == DEAD
    (listed,) = client.get("/api/v1/shares").json()["items"]  # an admin sees everybody's
    assert listed["created_by"] == "vera"
    assert client.delete(f"/api/v1/shares/{second['id']}").status_code == 204
    assert opened(client, second["token"]).json() == DEAD
    assert rows() == []

    made, revoked = audited(client, "report.share.create"), audited(client, "report.share.revoke")
    assert [e["username"] for e in made] == ["vera", "vera"]
    assert [(e["username"], e["detail"]) for e in revoked] == [
        ("admin", "Made by vera"),
        ("vera", None),
    ]
    assert made[0]["target"] == "Incident Report: staging" and "expires" in made[0]["detail"]
    assert not any(first["token"] in json.dumps(e) for e in made + revoked)


def test_api_tokens_cannot_share(client: TestClient) -> None:
    project(client)
    allow(client)
    scan = investigated(diagnosis())
    script = with_token(client, new_token(client)["token"])
    assert script.get("/api/v1/shares").status_code == 403
    assert script.post(f"/api/v1/investigations/{scan}/shares", json={}).status_code == 403


def test_a_person_has_a_limited_number_of_links(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    project(client)
    allow(client)
    monkeypatch.setattr(service, "MAX_PER_USER", 2)
    scan = investigated(diagnosis())
    first = share(client, scan)
    share(client, scan)
    response = client.post(f"/api/v1/investigations/{scan}/shares", json={})
    assert response.status_code == 409 and "Revoke one" in response.json()["detail"]
    expire(first["id"])
    share(client, scan)  # an expired one does not count


# --- Links that stop working -----------------------------------------------------------------


def test_links_that_do_not_work_all_say_the_same(client: TestClient) -> None:
    project(client)
    allow(client)
    scan = investigated(diagnosis())
    expired, revoked, off = (share(client, scan) for _ in range(3))
    expire(expired["id"])
    client.delete(f"/api/v1/shares/{revoked['id']}")
    unknown = "kiqshr_" + "a" * 43
    answers = [
        opened(client, t)
        for t in (expired["token"], revoked["token"], unknown, "", "x" * 900, "kiqshr_\u0661")
    ]
    allow(client, False)
    answers.append(opened(client, off["token"]))
    for answer in answers:
        assert (answer.status_code, answer.json()) == (404, DEAD)
        assert answer.headers["cache-control"] == "no-store"
        assert answer.headers.keys() == answers[0].headers.keys()


def test_turning_it_off_ends_every_link_for_good(client: TestClient) -> None:
    project(client)
    allow(client)
    token = share(client, investigated(diagnosis()))["token"]
    allow(client)  # saving "on" again changes nothing
    assert opened(client, token).status_code == 200
    allow(client, False)
    assert opened(client, token).status_code == 404
    allow(client)
    assert opened(client, token).status_code == 404 and rows() == []
    details = [e["detail"] for e in audited(client, "settings.sharing")]
    assert details == ["on", "off, 1 link ended", "on", "on"]


def test_an_expired_copy_is_deleted(client: TestClient) -> None:
    project(client)
    allow(client)
    expire(share(client, investigated(diagnosis()))["id"])
    assert len(rows()) == 1
    assert client.get("/api/v1/shares").json()["items"] == []
    assert rows() == []


def test_a_link_ends_with_its_creators_access(client: TestClient) -> None:
    user_id = member(client, "vera", ["shop"])
    allow(client)
    vera = sign_in(client, "vera", "vera-password")
    token = share(vera, investigated(diagnosis(), namespace="shop"))["token"]
    assert opened(client, token).status_code == 200

    (shop,) = client.get("/api/v1/projects").json()
    scopes = [{"cluster_id": CLUSTER, "namespaces": ["billing"]}]
    body = {
        "name": "Shop",
        "scopes": scopes,
        "members": [{"user_id": user_id, "role": "editor"}],
    }
    assert client.put(f"/api/v1/projects/{shop['id']}", json=body).status_code == 200
    assert opened(client, token).json() == DEAD
    (listed,) = client.get("/api/v1/shares").json()["items"]
    assert not listed["works"]


def test_a_link_waits_for_the_company_to_vouch_for_its_creator_again(client: TestClient) -> None:
    user_id = member(client, "vera", ["shop"])
    allow(client)
    vera = sign_in(client, "vera", "vera-password")
    token = share(vera, investigated(diagnosis(), namespace="shop"))["token"]

    def vouched_until(minutes: int) -> None:
        async def run() -> None:
            async with get_sessionmaker()() as session:
                until = datetime.now(UTC) + timedelta(minutes=minutes)
                await session.execute(
                    update(User).where(User.id == user_id).values(access_until=until)
                )
                await session.commit()

        asyncio.run(run())

    vouched_until(-1)
    assert opened(client, token).json() == DEAD
    vouched_until(5)
    assert opened(client, token).status_code == 200


@pytest.mark.parametrize("how", ["removed", "password reset"])
def test_a_link_ends_with_its_creator(client: TestClient, how: str) -> None:
    user_id = member(client, "vera", ["shop"])
    allow(client)
    vera = sign_in(client, "vera", "vera-password")
    token = share(vera, investigated(diagnosis(), namespace="shop"))["token"]
    if how == "removed":
        assert client.delete(f"/api/v1/users/{user_id}").status_code == 204
    else:
        client.patch(f"/api/v1/users/{user_id}", json={"reset_password": True})
    assert opened(client, token).json() == DEAD and rows() == []


@pytest.mark.parametrize("how", ["file", "all", "reset"])
def test_a_link_ends_with_its_cluster(client: TestClient, how: str) -> None:
    project(client)
    allow(client)
    token = share(client, investigated(diagnosis()))["token"]
    if how == "file":
        (file,) = client.get("/api/v1/settings/kubeconfigs").json()
        client.delete(f"/api/v1/settings/kubeconfigs/{file['id']}")
    elif how == "all":
        body = {"confirm": "remove clusters"}
        assert client.post("/api/v1/settings/danger/remove-clusters", json=body).is_success
    else:
        body = {"confirm": "reset workspace"}
        assert client.post("/api/v1/settings/danger/reset", json=body).is_success
    assert opened(client, token).json() == DEAD and rows() == []


# --- The open door ---------------------------------------------------------------------------


def test_the_public_route_is_rate_limited(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(service, "opens", service.Limiter(each=3, everyone=100))
    codes = [opened(client, "x").status_code for _ in range(5)]
    assert codes == [404, 404, 404, 429, 429]
    refused = opened(client, "x")
    assert refused.headers["retry-after"] and refused.headers["cache-control"] == "no-store"


def test_the_limit_is_bounded_and_holds_for_everybody_together() -> None:
    limiter = service.Limiter(each=2, everyone=5)
    assert [limiter.allow("a") for _ in range(3)] == [True, True, False]
    assert [limiter.allow(f"b{n}") for n in range(9)].count(True) == 3
    assert len(limiter._calls) <= 5
    limiter._minute = -1  # the next minute
    assert limiter.allow("a") and len(limiter._calls) == 1


def test_a_link_opens_nothing_else(client: TestClient) -> None:
    project(client)
    allow(client)
    scan = investigated(diagnosis())
    token = share(client, scan)["token"]
    for headers in ({"Authorization": f"Bearer {token}"}, {"Cookie": f"kubeiq_session={token}"}):
        outside = TestClient(client.app, headers=headers)
        for path in ("shares", "investigations", f"investigations/{scan}", "settings/sharing"):
            assert outside.get(f"/api/v1/{path}").status_code == 401, path
    assert stranger(client).get(OPEN).status_code == 405


def test_everything_else_needs_a_sign_in(client: TestClient) -> None:
    """Every route there is, asked by a stranger. A new public one has to be added here."""
    public = {
        ("post", OPEN),
        ("post", "/api/v1/auth/login"),
        ("post", "/api/v1/auth/login/code"),
        ("post", "/api/v1/auth/logout"),
        ("get", "/api/v1/auth/providers"),
        ("get", "/api/v1/auth/google/start"),
        ("get", "/api/v1/auth/google/callback"),
        ("get", "/api/v1/connect.sh"),
        # What anyone may read: it only names what to delete, no address and no cluster.
        ("get", "/api/v1/agent/uninstall.yaml"),
        # OpenID Connect sign-in (ADR 0039).
        ("get", "/api/v1/auth/sso/oidc/start"),
        ("get", "/api/v1/auth/sso/oidc/callback"),
        # SAML and LDAP, added by ee/ (ADR 0031).
        ("get", "/api/v1/auth/sso/saml/start"),
        ("post", "/api/v1/auth/sso/saml/acs"),
        ("get", "/api/v1/auth/sso/saml/finish"),
        ("post", "/api/v1/auth/sso/ldap/login"),
        # OAuth for the MCP endpoint (ADR 0054): public facts, a registration that gives nothing
        # until a signed-in person agrees, and doors that need a code or a token of their own.
        ("get", "/api/v1/oauth/resource"),
        ("get", "/api/v1/oauth/.well-known/oauth-authorization-server"),
        ("get", "/api/v1/oauth/.well-known/openid-configuration"),
        ("post", "/api/v1/oauth/register"),
        ("post", "/api/v1/oauth/token"),
        ("post", "/api/v1/oauth/revoke"),
    }
    paths = client.get("/openapi.json").json()["paths"]
    outside = stranger(client)
    opened_up = set()
    for path, methods in paths.items():
        for method in methods:
            if not path.startswith("/api/"):
                continue
            url = path.replace("{", "").replace("}", "")
            response = outside.request(method, url, json={}, follow_redirects=False)
            if response.status_code != 401:
                opened_up.add((method, path))
    assert ("post", OPEN) in opened_up
    assert not {(m, p) for m, p in opened_up - public if not p.startswith("/api/v1/connect")}
