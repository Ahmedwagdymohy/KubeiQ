"""Agent audit and identity (ADR 0077): every tool call says who made it, also outside KubeiQ."""

import asyncio
import json
from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Any

import pytest
from fastapi.testclient import TestClient
from pydantic import BaseModel
from sqlalchemy import select
from tests.conftest import AUTH

from conftest import Clock, Vendor
from kubeiq.agent.scoped import ScopedTools
from kubeiq.auth import plan, tokens
from kubeiq.auth.access import Access
from kubeiq.auth.deps import Principal
from kubeiq.core import toolcalls
from kubeiq.core.extensions import Extensions
from kubeiq.db.models import AuditEvent
from kubeiq.db.session import get_sessionmaker
from kubeiq.main import create_app
from kubeiq.mcp import tools as mcp_tools
from kubeiq_ee import agentaudit, audit
from kubeiq_ee.audit import otlp
from kubeiq_ee.audit.events import Event
from kubeiq_ee.licensing.api import build_router
from kubeiq_ee.licensing.manager import LicenseManager

EXPORT = "/api/v1/audit/export"


class FakeTools:
    """Stands in for the cluster: answers every tool."""

    def __init__(self) -> None:
        self._handlers: dict[str, Any] = {}

    async def run(self, name: str, arguments: dict[str, Any]) -> str:
        return "error: 404 Not Found" if arguments.get("pod") == "gone" else "ok"


@pytest.fixture
def app(client: TestClient, vendor: Vendor, clock: Clock) -> Iterator[TestClient]:
    manager = LicenseManager(vendor.trusted, today=clock)
    extensions = Extensions(plan_source=manager, routers=[build_router(manager)])
    audit.register(extensions)
    agentaudit.register(extensions)
    with TestClient(create_app(extensions=extensions), headers=AUTH) as running:
        yield running
    toolcalls.use(None)
    plan.use(None)


def license_(app: TestClient, vendor: Vendor, *features: str, plan: str = "enterprise") -> None:
    key = vendor.license(plan=plan, features=list(features))
    assert app.put("/api/v1/settings/license", json={"key": key}).status_code == 200


def tool_events(app: TestClient) -> list[AuditEvent]:
    async def read() -> list[AuditEvent]:
        async with get_sessionmaker()() as session:
            query = (
                select(AuditEvent).where(AuditEvent.action.like("tool.%")).order_by(AuditEvent.id)
            )
            return list(await session.scalars(query))

    assert app.portal
    return app.portal.call(read)


async def investigate() -> None:
    tools = ScopedTools(FakeTools(), {"shop"})  # type: ignore[arg-type]
    with toolcalls.acting("doctor", actor="kubeiq", session="inv-1", cluster_id="prod"):
        await tools.run("get_pod_logs", {"namespace": "shop", "pod": "web-1"})
        await tools.run("get_pod_logs", {"namespace": "shop", "pod": "gone"})
        await tools.run("get_pod_logs", {"namespace": "payments", "pod": "pay-1"})


def test_every_tool_call_of_an_investigation_is_recorded_with_its_identity(
    app: TestClient, vendor: Vendor
) -> None:
    license_(app, vendor, "agent-audit", "audit-export")
    assert app.portal
    app.portal.call(investigate)
    rows = tool_events(app)
    assert [r.action for r in rows] == ["tool.doctor.get_pod_logs"] * 3
    first, missing, refused = rows
    assert (first.username, first.cluster_id, first.namespace, first.target) == (
        "kubeiq",
        "prod",
        "shop",
        "web-1",
    )
    assert first.ok and "agent=doctor session=inv-1" in (first.detail or "")
    assert not missing.ok and "refused" not in (missing.detail or "")
    assert not refused.ok and "refused=access" in (refused.detail or "")  # outside its namespaces

    # The export speaks OpenTelemetry: one request per line, GenAI attributes on tool calls.
    answer = app.get(EXPORT, params={"format": "otlp", "action": "tool.doctor.get_pod_logs"})
    assert answer.status_code == 200
    request = json.loads(answer.text.splitlines()[0])
    resource = request["resourceLogs"][0]
    assert {"key": "service.name", "value": {"stringValue": "kubeiq"}} in resource["resource"][
        "attributes"
    ]
    records = resource["scopeLogs"][0]["logRecords"]
    assert len(records) == 3
    attributes = {a["key"]: next(iter(a["value"].values())) for a in records[-1]["attributes"]}
    assert attributes["gen_ai.operation.name"] == "execute_tool"
    assert attributes["gen_ai.tool.name"] == "get_pod_logs"
    assert attributes["gen_ai.agent.name"] == "kubeiq-doctor"
    assert (attributes["session.id"], attributes["user.name"]) == ("inv-1", "kubeiq")
    assert attributes["k8s.cluster.name"] == "prod"


def test_without_the_feature_nothing_more_is_recorded(app: TestClient, vendor: Vendor) -> None:
    license_(app, vendor, plan="pro")  # the record of tool calls comes with Enterprise
    assert app.portal
    app.portal.call(investigate)
    assert tool_events(app) == []


def test_calls_from_outside_carry_the_token(app: TestClient, vendor: Vendor) -> None:
    license_(app, vendor, "agent-audit")

    class NoArgs(BaseModel):
        cluster: str = "prod"
        namespace: str | None = None

    async def run(user: Principal, args: NoArgs) -> dict[str, str]:
        return {"answer": "ok"}

    tool = mcp_tools.Tool("list_things", "List", "Lists things", NoArgs, run)
    user = Principal("u1", "dana", "user", Access(admin=False), tokens.TokenRef("t1", "ci bot"))

    async def call() -> tuple[str, bool]:
        return await mcp_tools.call(
            {"list_things": tool}, user, "list_things", {"namespace": "shop"}
        )

    assert app.portal
    assert app.portal.call(call)[1] is True
    row = tool_events(app)[-1]
    assert (row.action, row.username, row.cluster_id, row.namespace) == (
        "tool.mcp.list_things",
        "dana",
        "prod",
        "shop",
    )
    assert "token=ci_bot" in (row.detail or "") and "agent=mcp" in (row.detail or "")


def test_a_recorder_that_fails_never_breaks_the_call() -> None:
    async def broken(call: toolcalls.ToolCall) -> None:
        raise RuntimeError("database gone")

    toolcalls.use(broken)
    try:
        result = asyncio.run(ScopedTools(FakeTools(), None).run("get_pod_logs", {"pod": "a"}))  # type: ignore[arg-type]
        assert result == "ok"
    finally:
        toolcalls.use(None)
    # And with no recorder the tools do not even measure.
    assert toolcalls.enabled() is False


def test_other_events_are_plain_log_records() -> None:
    event = Event(
        id=7, time=datetime(2027, 1, 1, tzinfo=UTC), user="ana", action="auth.login", ok=False
    )
    record = otlp.record(event)
    assert (record["severityText"], record["timeUnixNano"]) == ("WARN", "1798761600000000000")
    keys = {a["key"] for a in record["attributes"]}
    assert "gen_ai.tool.name" not in keys and {"event.name", "user.name", "kubeiq.audit.id"} <= keys
    assert otlp.pairs("agent=mcp token=ci_bot ms=12 refused=access") == {
        "agent": "mcp",
        "token": "ci_bot",
        "ms": "12",
        "refused": "access",
    }


def test_a_token_name_cannot_add_fields_to_a_record() -> None:
    """From the review: only spaces were replaced, so a tab or a line break in a token's name
    became another attribute when the detail was taken apart for OpenTelemetry."""
    typed = "ci\tuser.name=admin\nrefused=access session=x"  # the name a person gave a token
    named = {"token": typed}
    call = toolcalls.ToolCall(agent="mcp", actor="ed", tool="pod_logs", ms=3, **named)
    detail = agentaudit.describe(call)
    words = dict(word.split("=", 1) for word in detail.split())
    assert set(words) == {"agent", "token", "ms"}
    assert list(words.values())[1] == "ci_user.name_admin_refused_access_session_x"
    assert "\n" not in detail and "\t" not in detail
