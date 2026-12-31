"""Incident reports: the facts, the Slack message and the Markdown file; hostile cluster text
stays text; times from Watch and whole reports only for people who may see them."""

import asyncio
import re
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient

from kubeiq.agent.evidence import EvidenceItem
from kubeiq.auth import plan
from kubeiq.collectors.models import Gap
from kubeiq.core import config
from kubeiq.db.models import Investigation, InvestigationStatus
from kubeiq.db.session import get_sessionmaker
from kubeiq.investigations.report import tidy, when
from kubeiq.investigations.report_text import markdown_block, markdown_text, slack_code, slack_text
from tests.test_settings import KUBECONFIG
from tests.test_watch import CLUSTER, FIX, NOW, diagnosis, project, sync
from tests.test_watch import report as found

PROOF = EvidenceItem(
    kind="log",
    ref="Pod/shop/payment-1",
    title="Log of container app",
    text="KeyError: 'DATABASE_URL'",
    line=12,
)


def investigated(*diagnoses: Any, namespace: str | None = None, **kw: Any) -> str:
    """A finished investigation in the database, scanned two minutes after NOW."""
    result = found(*diagnoses, gaps=kw.pop("gaps", None))
    result.namespace = namespace
    result.checked = {"pods": 8, "workloads": 1}

    async def run() -> str:
        async with get_sessionmaker()() as session:
            row = Investigation(
                cluster_id=CLUSTER,
                namespace=namespace,
                status=InvestigationStatus.COMPLETED,
                started_at=NOW + timedelta(minutes=2),
                finished_at=NOW + timedelta(minutes=3),
                report=result.model_dump(mode="json"),
                **kw,
            )
            session.add(row)
            await session.commit()
            return row.id

    return asyncio.run(run())


def get_report(client: TestClient, investigation: str, incident: str | None = None) -> Any:
    params = {"incident_id": incident} if incident else {}
    response = client.get(f"/api/v1/investigations/{investigation}/report", params=params)
    assert response.status_code == 200, response.text
    return response.json()


def test_the_slack_message_for_one_diagnosis(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    project(client)
    sync(found(diagnosis()))
    scan = investigated(diagnosis(proof=[PROOF]))
    body = get_report(client, scan, "Deployment/shop/payment")
    assert body["slack"].splitlines() == [
        "*payment: CrashLoopBackOff*",
        "Deployment in shop on staging, since 21 Dec 2026, 09:14 UTC",
        "*Root cause:* Environment variable DATABASE_URL is missing",
        "*Fix:*",
        "```",
        FIX,  # exactly as in the app, placeholder included
        "```",
    ]
    assert body["link"] is None

    monkeypatch.setenv("KUBEIQ_APP_URL", "https://kubeiq.example.com/")
    config.get_settings.cache_clear()
    body = get_report(client, scan, "Deployment/shop/payment")
    assert body["slack"].splitlines()[-1] == (
        f"https://kubeiq.example.com/doctor?id={scan}&focus=Deployment%2Fshop%2Fpayment"
    )


def test_the_post_mortem_has_the_timeline_the_proof_and_the_fix(client: TestClient) -> None:
    project(client)
    sync(found(diagnosis()))
    sync(found(), minutes=48)
    scan = investigated(
        diagnosis(proof=[PROOF], verify=["kubectl rollout status deployment/payment -n shop"]),
        diagnosis("Deployment/shop/web", severity="warning", root_cause="Probe port is wrong"),
        gaps=[Gap(collector="logs", error="secret-internal-host refused")],
    )
    body = get_report(client, scan)
    assert body["timeline"] == [
        {"when": "21 Dec 2026, 09:14 UTC", "label": "First seen", "text": "payment"},
        {
            "when": "21 Dec 2026, 09:16 UTC",
            "label": "Scanned by Cluster Doctor",
            "text": "2 issues found in all namespaces",
        },
        {"when": "21 Dec 2026, 10:02 UTC", "label": "Resolved", "text": "payment"},
    ]
    assert body["timeline_note"] == "Watch has no record of when 1 of the issues began"
    assert body["summary"] == (
        "2 issues found on staging (all namespaces): 1 critical, 1 warning. "
        "First, payment: CrashLoopBackOff: Environment variable DATABASE_URL is missing."
    )
    text = body["markdown"]
    assert text.startswith("# Incident Report: staging\n\n- **Cluster:** staging\n")
    assert "- **Scanned:** 21 Dec 2026, 09:16 UTC\n- **Checked:** 8 pods, 1 workload\n" in text
    assert "- **Could not read:** logs" in text and "secret-internal-host" not in text
    assert "- **State:** Resolved 21 Dec 2026, 10:02 UTC" in text
    assert "Log of container app, line 12, `Pod/shop/payment-1`" in text
    assert "```text\nKeyError: 'DATABASE_URL'\n```" in text
    assert f"```sh\n{FIX}\n```\n\nReplace the values in angle brackets" in text
    assert "#### Check That It Worked\n\n```sh\nkubectl rollout status" in text
    assert "Nothing was recorded that proves this cause" in text  # web has no proof
    assert body["filename"] == "kubeiq-staging-2026-12-21-0916"
    assert "And" not in body["slack"] and body["slack"].count("*Root cause:*") == 2


def test_commands_that_only_look_are_not_called_a_fix(client: TestClient) -> None:
    project(client)
    look = "kubectl logs payment-1 -n shop"
    body = get_report(client, investigated(diagnosis(commands=[look])))
    assert f"*Look next:*\n```\n{look}\n```" in body["slack"] and "*Fix:*" not in body["slack"]
    assert f"#### Look Next\n\n```sh\n{look}\n```" in body["markdown"]


def test_an_earlier_incident_is_not_this_one(client: TestClient) -> None:
    project(client)
    sync(found(diagnosis()), minutes=-60)
    sync(found(), minutes=-30)  # resolved before the scan
    scan = investigated(diagnosis())
    issue = get_report(client, scan)["issues"][0]
    assert issue["since"] is None and issue["state"] is None

    sync(found(diagnosis()), minutes=4)  # Watch notices one round after the scan did
    issue = get_report(client, scan)["issues"][0]
    assert issue["since"] == "21 Dec 2026, 09:16 UTC"  # the scan saw it first
    assert issue["recurrence"] == "Second time in 7 days"


def test_what_could_not_be_read_is_not_counted_as_checked(client: TestClient) -> None:
    unread = investigated(gaps=[Gap(collector="pods", error="Cluster unreachable")])
    markdown = get_report(client, unread)["markdown"]
    assert "8 pods" not in markdown
    assert "1 workload" in markdown


def test_healthy_long_and_unfinished_investigations(client: TestClient) -> None:
    project(client)
    healthy = get_report(client, investigated())
    assert healthy["slack"].startswith("*No issues found on staging, all namespaces*")
    assert "## Root Cause" not in healthy["markdown"]

    many = get_report(client, investigated(*[diagnosis(f"Deployment/shop/w{n}") for n in range(7)]))
    assert many["slack"].count("*Root cause:*") == 5 and "And 2 more" in many["slack"]
    assert many["markdown"].count("**Root cause:**") == 7

    async def unfinished() -> str:
        async with get_sessionmaker()() as session:
            row = Investigation(cluster_id=CLUSTER, status=InvestigationStatus.FAILED, error="x")
            session.add(row)
            await session.commit()
            return row.id

    response = client.get(f"/api/v1/investigations/{asyncio.run(unfinished())}/report")
    assert response.status_code == 409


def test_who_may_open_a_report(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(plan, "max_projects", lambda: 9)
    monkeypatch.setattr(plan, "max_users", lambda: 9)
    client.post("/api/v1/settings/kubeconfigs", json={"name": "staging", "content": KUBECONFIG})
    people = {}
    for name, namespaces in (("shop", ["shop"]), ("billing", ["billing"]), ("outsider", None)):
        user = client.post(
            "/api/v1/users", json={"username": name, "password": f"{name}-password"}
        ).json()
        if namespaces is not None:
            team = {
                "name": f"Team {name}",
                "scopes": [{"cluster_id": CLUSTER, "namespaces": namespaces}],
                "members": [{"user_id": user["id"], "role": "viewer"}],
            }
            assert client.post("/api/v1/projects", json=team).status_code < 300
        people[name] = TestClient(client.app)
        login = {"username": name, "password": f"{name}-password"}
        assert people[name].post("/api/v1/auth/login", json=login).status_code == 200

    sync(found(diagnosis(), diagnosis("Node/worker-1")))
    in_shop = investigated(diagnosis(), diagnosis("Node/worker-1"), namespace="shop")
    everywhere = investigated(diagnosis())

    def status(name: str, scan: str) -> int:
        return people[name].get(f"/api/v1/investigations/{scan}/report").status_code

    assert status("shop", in_shop) == 200
    assert status("shop", everywhere) == 404  # it covers namespaces they cannot see
    assert status("billing", in_shop) == 404 and status("outsider", in_shop) == 404
    assert TestClient(client.app).get(f"/api/v1/investigations/{in_shop}/report").status_code == 401

    # Watch's record of a node is not theirs to read, although the scan showed them the node.
    shop = {i["workload"]: i for i in get_report(people["shop"], in_shop)["issues"]}
    assert shop["Deployment/shop/payment"]["since"] and not shop["Node/worker-1"]["since"]
    assert all(i["since"] for i in get_report(client, in_shop)["issues"])

    missing = client.get(
        f"/api/v1/investigations/{in_shop}/report", params={"incident_id": "Deployment/x/y"}
    )
    assert missing.status_code == 404


HOSTILE = (
    "<!channel> <@U123> <#C1|general> <https://evil.example|click> @here *bold* _it_ ~gone~ "
    "`code` [login](https://evil.example/x) ![i](http://evil.example/i.png) <img src=x> "
    "www.evil.example me@evil.example &lt;b&gt;\n# Heading\n```\n- list DATABASE_URL"
)


def test_hostile_text_cannot_call_link_or_format_in_slack() -> None:
    text = slack_text(HOSTILE)
    assert "\n" not in text and not re.search(r"[<>*~]", text)
    assert "DATABASE_URL" in text and " _it_ " not in text
    assert not re.search(r"(?<!\w)@\w", text)
    # Every address sits in a code span, where Slack does not link it; no other code spans exist.
    spans = re.findall(r"`([^`]*)`", text)
    assert all("evil.example" in s for s in spans)
    assert "evil.example" not in re.sub(r"`[^`]*`", "", text)

    block = slack_code("echo <!channel> <@U1> <http://evil.example|x> ``` --set url=<database-url>")
    assert block.count("```") == 2
    assert "<!" not in block and "<@" not in block and "<http" not in block
    assert "<database-url>" in block


def test_hostile_text_stays_text_in_markdown() -> None:
    text = markdown_text(HOSTILE)
    assert "\n" not in text
    outside = re.sub(r"(?<!\\)`[^`]*`", "", text)
    assert "evil.example" not in outside
    assert not re.search(r"(?<!\\)[*\[\]<>~`]", outside)
    assert "\\&lt;" in outside and "\\_it\\_" in outside and "DATABASE_URL" in outside
    assert not re.search(r"(?<!\w)@\w", outside)
    for start in ("# x", "- x", "+ x", "=== x", "> x"):
        assert markdown_text(start).startswith("\\")
    assert markdown_text("1. x") == "1\\. x"
    block = markdown_block("a\n```\n# out\n````")
    assert block.startswith("`````text\n") and block.endswith("\n`````")


def test_what_leaves_is_redacted_and_has_nothing_hidden(client: TestClient) -> None:
    assert tidy("\x1b[31mred\x1b[0m \u202egnp.exe DB_PASSWORD=hunter2") == (
        "red gnp.exe DB_PASSWORD=[REDACTED]"
    )
    command = "kubectl set env deployment/x DB_PASSWORD=<db-password> -n shop"
    assert tidy(command) == command

    project(client)
    leak = PROOF.model_copy(update={"text": "login failed password=hunter2"})
    scan = investigated(diagnosis(proof=[leak], root_cause="<!channel> token=abc123secret"))
    raw = client.get(f"/api/v1/investigations/{scan}/report").text
    assert "hunter2" not in raw and "abc123secret" not in raw
    body = get_report(client, scan)
    assert "<!channel>" not in body["slack"] and "<!channel>" not in body["markdown"]


def test_times_are_utc_whatever_the_database_returns() -> None:
    assert when(datetime(2026, 1, 2, 3, 4)) == "2 Jan 2026, 03:04 UTC"
    assert when(datetime(2026, 1, 2, 3, 4, tzinfo=UTC)) == "2 Jan 2026, 03:04 UTC"
