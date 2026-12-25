"""What is new since the last scan, and the one message about it. Mostly about what must not be
called new: a wrong "new" at three in the morning teaches people to ignore the right ones."""

import asyncio
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from kubeiq.db.models import AlertOutbox, SecurityScan
from kubeiq.db.session import get_sessionmaker
from kubeiq.network.models import Direction, WorkloadCoverage
from kubeiq.notifications import channels, outbox
from kubeiq.notifications.models import Alert
from kubeiq.products.security import compare, service
from kubeiq.products.security.models import (
    Check,
    FailedImage,
    Finding,
    NodeChecks,
    NodeResult,
    ScanResult,
    Severity,
    Source,
    Target,
    ToolRun,
    Vulnerability,
)
from tests.test_notifications import SLACK
from tests.test_security import CLUSTER, KUBECONFIG, _viewer

PARAMS = {"cluster_id": CLUSTER}
AT = datetime(2026, 12, 20, 2, tzinfo=UTC)


def finding(
    name: str,
    check: str = "C-0001",
    tool: Source = "kubescape",
    severity: Severity = "critical",
    namespace: str | None = "shop",
    kind: str = "Deployment",
    *more: Check,
) -> Finding:
    target = Target(kind=kind, name=name, namespace=namespace)
    checks = [Check(tool=tool, id=check, name=check), *more]
    key = f"{target.ref}:" + "+".join(f"{c.tool}:{c.id}" for c in checks)
    return Finding(
        key=key,
        title=f"Problem {check}",
        severity=severity,
        category="workload",
        target=target,
        checks=checks,
    )


def cve(
    cve_id: str, *names: str, image: str = "shop/web:1", fixed: str | None = "2.0", **more: Any
) -> Vulnerability:
    return Vulnerability(
        id=cve_id,
        severity=more.pop("severity", "critical"),
        package=more.pop("package", "openssl"),
        installed="1.0",
        fixed=fixed,
        title=cve_id,
        image=image,
        workloads=[Target(kind="Deployment", name=n, namespace="shop") for n in names],
        **more,
    )


def runs(**changes: dict[str, Any]) -> list[ToolRun]:
    base = {
        "trivy": ToolRun(tool="trivy", version="0.75", ok=True, rules="t1"),
        "kubescape": ToolRun(tool="kubescape", version="4.0", ok=True, rules="k1"),
        "kubeiq": ToolRun(tool="kubeiq", version="0.5", ok=True),
    }
    return [run.model_copy(update=changes.get(name, {})) for name, run in base.items()]


def before(
    result: ScanResult, ran: list[ToolRun] | None = None, at: datetime = AT, **more: Any
) -> compare.Before:
    return compare.Before(
        at=at,
        runs={r.tool: r for r in ran or runs()},
        findings=result.findings,
        vulnerabilities=result.vulnerabilities,
        images_failed={i.image for i in result.images_failed},
        **more,
    )


def found(*findings: Finding, **more: Any) -> ScanResult:
    return ScanResult(findings=list(findings), **more)


def diff(
    now: ScanResult, *scans: compare.Before, ran: list[ToolRun] | None = None, **more: Any
) -> compare.Change:
    return compare.compare(now, ran or runs(), scans, more.get("nodes", set()))


# --- New and fixed -----------------------------------------------------------------------------
def test_new_and_fixed() -> None:
    old = before(found(finding("web"), finding("api")))
    change = diff(found(finding("web"), finding("worker")), old)
    assert change.findings == {finding("worker").key}
    assert [f.target.name for f in change.fixed] == ["api"]
    assert change.comparison.state == "compared" and change.comparison.since == AT


def test_the_first_scan_has_nothing_new() -> None:
    change = diff(found(finding("web")))
    assert change.comparison.state == "first" and not change.findings


def test_a_scanner_that_failed_before_does_not_flood() -> None:
    failed = before(found(), runs(kubescape={"ok": False}), at=AT + timedelta(days=1))
    good = before(found(finding("web")), runs())
    # Compared with the last scan it worked in: only what appeared since is new.
    change = diff(found(finding("web"), finding("api")), failed, good)
    assert change.findings == {finding("api").key}
    # It never worked: nothing can be said.
    change = diff(found(finding("web")), failed)
    assert not change.findings and "Kubescape had not worked" in change.comparison.notes[0]


def test_a_scanner_that_fails_now_fixes_nothing() -> None:
    old = before(found(finding("web"), finding("x", "KSV-1", "trivy")))
    change = diff(found(), old, ran=runs(kubescape={"ok": False}))
    assert [f.target.name for f in change.fixed] == ["x"]
    assert "did not finish this time" in change.comparison.notes[0]


def test_a_new_scanner_version_says_nothing_is_new() -> None:
    old = before(found(finding("web")))
    now = found(finding("api"), finding("y", "KSV-2", "trivy"))
    change = diff(now, old, ran=runs(kubescape={"version": "4.1"}))
    assert change.findings == {finding("y", "KSV-2", "trivy").key}  # Trivy is as before
    assert not change.fixed and "Kubescape was updated" in change.comparison.notes[0]


def test_rules_that_were_added_are_not_new_problems() -> None:
    old = before(found(finding("web", "C-0001")))
    now = found(finding("web", "C-0001"), finding("web", "C-9999"), finding("api", "C-0001"))
    change = diff(now, old, ran=runs(kubescape={"rules": "k2"}))
    assert change.findings == {finding("api", "C-0001").key}
    assert "got new rules" in change.comparison.notes[0]
    # A control it already evaluated, without a failure, is not a new rule.
    old.controls.add("C-9999")
    assert len(diff(now, old, ran=runs(kubescape={"rules": "k2"})).findings) == 2


def test_the_same_problem_seen_by_another_scanner_is_not_new() -> None:
    """Trivy failed last night, so only Kubescape's half of the merged finding was there."""
    both = finding(
        "web", "C-0001", "kubescape", "critical", "shop", "Deployment",
        Check(tool="trivy", id="KSV-1", name="x"),
    )  # fmt: skip
    change = diff(found(both), before(found(finding("web")), runs()))
    assert both.key != finding("web").key and not change.findings and not change.fixed


def test_kubeiqs_own_checks_after_a_change_of_permissions() -> None:
    old = before(found(), runs(kubeiq={"notes": ["May not read network policies"]}))
    change = diff(found(finding("web", "NET-INGRESS", "kubeiq")), old)
    assert not change.findings and "same things as before" in change.comparison.notes[0]


# --- Vulnerabilities ---------------------------------------------------------------------------
def vulnerable(*found_: Vulnerability, **more: Any) -> ScanResult:
    return ScanResult(vulnerabilities=list(found_), **more)


def test_vulnerabilities_go_by_workload_not_by_image() -> None:
    old = before(vulnerable(cve("CVE-1", "web")))
    now = vulnerable(
        cve("CVE-1", "web", image="shop/web:2"), cve("CVE-2", "web", image="shop/web:2")
    )
    change = diff(now, old)
    assert {(v[1], v[3]) for v in change.vulnerabilities} == {("CVE-2", "shop/Deployment/web")}
    assert not change.fixed
    # The workload got an image without it.
    change = diff(vulnerable(), before(vulnerable(cve("CVE-1", "web"), cve("CVE-2", "web"))))
    assert [(f.kind, f.title) for f in change.fixed] == [("vulnerabilities", "2 vulnerabilities")]


def test_an_image_that_could_not_be_scanned() -> None:
    failed = [FailedImage(image="shop/web:1", error="no access")]
    coverage = WorkloadCoverage(
        kind="Deployment",
        name="web",
        namespace="shop",
        ingress=Direction(state="none"),
        egress=Direction(state="none"),
    )
    # It failed before: what it has is not new.
    old = before(ScanResult(images_failed=failed), workloads={"shop/Deployment/web"})
    change = diff(vulnerable(cve("CVE-1", "web")), old)
    assert not change.vulnerabilities and "could not be scanned" in change.comparison.notes[0]
    # It moved on to another version since: still not known.
    change = diff(vulnerable(cve("CVE-1", "web", image="shop/web:2")), old)
    assert not change.vulnerabilities
    # A workload that was not there is new, whatever failed.
    change = diff(vulnerable(cve("CVE-1", "api", image="shop/api:1")), old)
    assert len(change.vulnerabilities) == 1
    # It fails now: nothing is fixed.
    now = ScanResult(images_failed=failed, coverage=[coverage])
    assert not diff(now, before(vulnerable(cve("CVE-1", "web")))).fixed


def test_a_node_that_joins_brings_no_new_findings() -> None:
    bench = ToolRun(tool="kube-bench", version="cis-1.12", ok=True)

    def on(node: str) -> Finding:
        return finding(node, "4.2.1", "kube-bench", "high", None, "Node")

    old = before(found(on("n1")), [bench], nodes={"n1", "n3"})
    change = compare.compare(
        found(on("n1"), on("n2"), on("n3")), [bench], [old], {"n1", "n2", "n3"}
    )
    assert change.findings == {on("n3").key}
    # One that is gone fixed nothing.
    assert not compare.compare(found(), [bench], [old], {"n3"}).fixed


# --- Stored, shown and sent --------------------------------------------------------------------
def scan(result: ScanResult, ran: list[ToolRun] | None = None, minutes: int = 0) -> str:
    async def run() -> str:
        async with get_sessionmaker()() as session:
            row = SecurityScan(
                cluster_id=CLUSTER,
                started_by="admin",
                started_at=datetime.now(UTC) - timedelta(hours=2) + timedelta(minutes=minutes),
            )
            session.add(row)
            await session.commit()
        nodes = NodeChecks(state="ok", nodes=[NodeResult(name="n1", state="ok")])
        await service.save(row.id, result, ran or runs(), {}, None, nodes, "staging")
        return row.id

    return asyncio.run(run())


def waiting() -> list[Alert]:
    async def run() -> list[Alert]:
        async with get_sessionmaker()() as session:
            rows = await session.scalars(select(AlertOutbox))
            return [Alert.model_validate(r.alert) for r in rows.all()]

    return asyncio.run(run())


def deliver(now: datetime | None = None) -> list[Alert]:
    async def run() -> list[Alert]:
        async with get_sessionmaker()() as session:
            return await outbox.deliver(session, now)

    return asyncio.run(run())


def test_one_message_for_a_scan(client: TestClient) -> None:
    scan(found(finding("web"), vulnerabilities=[cve("CVE-1", "web")]))
    assert waiting() == []  # the first scan
    many = [finding(f"w{i}", severity="critical") for i in range(30)]
    now = ScanResult(
        findings=[finding("web"), *many, finding("low", severity="medium")],
        vulnerabilities=[
            cve("CVE-1", "web"),
            cve("CVE-2", "web"),
            cve("CVE-2", "web", image="shop/side:1"),  # the same thing to fix
            cve("CVE-3", "web", fixed=None),  # nothing to do about it yet
        ],
    )
    scan(now, minutes=10)
    (message,) = waiting()
    assert message.rule == "security.new"
    assert message.title == (
        "Security scan of staging: 30 new critical findings and 1 new critical vulnerability with "
        "a fix"
    )
    lines = message.text.splitlines()
    assert len(lines) == 5 and lines[-1] == "And 27 more" and "fixed in 2.0" in lines[3]
    scan(now, minutes=20)
    assert len(waiting()) == 1  # nothing new in the next


def test_a_message_nobody_can_get_holds_up_no_other(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """More of them than one round sends: for a cluster without a channel, then for a channel that
    is down. Another channel's message still goes out."""
    tried: list[str] = []

    def send(kind: str, config: dict[str, Any], alert: Alert) -> None:
        tried.append(kind)
        if kind == "slack":
            raise RuntimeError("down")

    monkeypatch.setattr(channels, "send", send)
    monkeypatch.setattr(outbox, "BATCH", 3)
    slack = {"id": "s", "type": "slack", "name": "Down", "config": {}, "enabled": True}
    teams = {"id": "t", "type": "teams", "name": "Up", "config": {}, "enabled": True}

    def alert(n: int) -> Alert:
        key = f"security.new:{n}"
        return Alert(
            key=key, rule="security.new", cluster_id=None, cluster=None, title=str(n), text=""
        )

    async def receivers(_: Any, message: Alert, __: datetime) -> list[dict[str, Any]]:
        number = int(message.title)
        return [] if number < 5 else [slack] if number < 10 else [teams]

    async def run() -> list[Alert]:
        async with get_sessionmaker()() as session:
            for n in range(12):
                await outbox.put(session, alert(n), datetime.now(UTC) - timedelta(minutes=20 - n))
            await session.commit()
            return await outbox.deliver(session)

    monkeypatch.setattr(outbox.service, "receivers", receivers)
    monkeypatch.setattr(outbox.service, "decrypted", lambda channel: channel)
    assert [a.title for a in asyncio.run(run())] == ["10", "11"]
    assert tried.count("slack") == 1  # asked once, not once for each message


def test_no_message_after_an_upgrade_or_a_failure(client: TestClient) -> None:
    scan(found(finding("web")))
    now = found(finding("web"), finding("api"), vulnerabilities=[cve("CVE-9", "web")])
    scan(now, runs(kubescape={"version": "5"}, trivy={"version": "1"}), 10)
    scan(found(), runs(kubescape={"ok": False}, trivy={"ok": False}), 20)
    assert waiting() == []
    # The failed one in between does not hide what is new since the good one before it.
    after = found(
        finding("web"), finding("api"), finding("db"), vulnerabilities=now.vulnerabilities
    )
    scan(after, runs(kubescape={"version": "5"}, trivy={"version": "1"}), 30)
    (message,) = waiting()
    assert "1 new critical finding" in message.title and "db" in message.text


def test_names_from_the_cluster_cannot_format_a_message(client: TestClient) -> None:
    scan(found())
    bad = finding("web")
    bad.title = "<https://evil.example|click> @channel *now*"
    scan(found(bad), minutes=10)
    (message,) = waiting()
    assert not set("<>|*@") & set(message.text) and "://" not in message.text


def test_the_ui_gets_what_changed_in_the_readers_namespaces(client: TestClient) -> None:
    viewer = _viewer(client, ["shop"])
    ran = [*runs(), ToolRun(tool="kube-bench", version="cis-1.12", ok=True)]
    old = found(
        finding("web"),
        finding("gone"),
        finding("secret", namespace="other"),
        finding("n1", "4.2.1", "kube-bench", "high", None, "Node"),
    )
    scan(old, ran)
    changed = [*runs(), ToolRun(tool="kube-bench", version="cis-2", ok=True)]
    now = found(finding("web"), finding("api"), finding("hidden", namespace="other"))
    scan(now, changed, 10)
    path = "/api/v1/security/overview"
    seen = client.get(path, params=PARAMS).json()["changes"]
    assert (seen["findings"], seen["fixed_total"], seen["critical"]) == (2, 2, 2)
    assert any("kube-bench" in n for n in seen["notes"])
    overview = viewer.get(path, params=PARAMS).json()
    seen = overview["changes"]
    assert (seen["findings"], seen["fixed_total"]) == (1, 1)
    assert [f["target"]["name"] for f in seen["top"]] == ["api"]
    assert [f["target"]["name"] for f in seen["fixed"]] == ["gone"]
    # Nothing about the nodes, nor how the other namespaces develop.
    assert "kube-bench" not in viewer.get(path, params=PARAMS).text
    assert overview["history"][0]["critical"] is None
    rows = viewer.get("/api/v1/security/findings", params=PARAMS).json()
    assert {f["target"]["name"]: f["new"] for f in rows} == {"web": False, "api": True}


# --- The outbox --------------------------------------------------------------------------------
@pytest.fixture
def sent(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> list[Alert]:
    client.post("/api/v1/settings/kubeconfigs", json={"name": "staging", "content": KUBECONFIG})
    scopes = [{"cluster_id": CLUSTER, "namespaces": []}]
    client.post("/api/v1/projects", json={"name": "All", "scopes": scopes, "members": []})
    client.post("/api/v1/settings/notifications/channels", json=SLACK)
    out: list[Alert] = []
    monkeypatch.setattr(channels, "send", lambda kind, config, alert: out.append(alert))
    return out


def rules(client: TestClient, **change: Any) -> None:
    saved = client.get("/api/v1/settings/notifications").json()["rules"]
    answer = client.put("/api/v1/settings/notifications/rules", json=saved | change)
    assert answer.status_code == 200, answer.text


def test_it_is_sent_once_whoever_sends(client: TestClient, sent: list[Alert]) -> None:
    scan(found())
    scan(found(finding("web")), minutes=10)

    async def together() -> int:
        async def one() -> int:
            async with get_sessionmaker()() as session:
                return len(await outbox.deliver(session))

        return sum(await asyncio.gather(one(), one(), one()))

    assert asyncio.run(together()) == 1 and len(sent) == 1
    assert deliver() == []
    assert sent[0].title.startswith("Security scan of staging: 1 new critical finding")


def test_it_waits_for_the_end_of_quiet_hours_but_not_for_ever(
    client: TestClient, sent: list[Alert]
) -> None:
    now = datetime.now(UTC)
    quiet = {
        "quiet_start": now.hour,
        "quiet_end": (now.hour + 1) % 24,
    }
    rules(client, **quiet)
    scan(found())
    scan(found(finding("web")), minutes=10)
    assert deliver(now) == [] and sent == []
    assert len(deliver(now + timedelta(hours=2))) == 1
    scan(found(finding("web"), finding("api")), minutes=20)
    assert deliver(now + timedelta(hours=25, minutes=5)) == []  # old news


def test_the_rule_and_the_project_decide(client: TestClient, sent: list[Alert]) -> None:
    enabled = client.get("/api/v1/settings/notifications").json()["rules"]["enabled"]
    assert "security.new" in enabled and "runtime.alert" not in enabled
    rules(client, enabled=[r for r in enabled if r != "security.new"])
    scan(found())
    scan(found(finding("web")), minutes=10)
    assert deliver() == [] and sent == []


def test_a_channel_that_is_down_gets_it_later(
    client: TestClient, sent: list[Alert], monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*_: Any) -> None:
        raise channels.ChannelError("no answer")

    scan(found())
    scan(found(finding("web")), minutes=10)
    monkeypatch.setattr(channels, "send", broken)
    assert deliver() == []
    monkeypatch.setattr(channels, "send", lambda kind, config, alert: sent.append(alert))
    assert len(deliver()) == 1
