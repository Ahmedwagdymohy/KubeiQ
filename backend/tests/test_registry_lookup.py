"""Registry tag lookup (ADR 0030): which tag is nearest, what the registry is asked and how it can
misbehave, where KubeiQ refuses to go, and that a suggestion never looks like a certain fix."""

import asyncio
import json
import time
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from kubernetes.client import ApiClient

from kubeiq.agent import service as agent_service
from kubeiq.agent.diagnosis import DiagnosisReport, from_rules
from kubeiq.collectors.models import EvidenceBundle, NearbyTag, ProgressEvent, Scope
from kubeiq.core import addresses, public_https
from kubeiq.core.config import Settings
from kubeiq.db.models import Investigation
from kubeiq.detectors.containers import detect_image_pull, unknown_tags
from kubeiq.detectors.correlate import correlate
from kubeiq.fixes import plan
from kubeiq.investigations import report as incident_report
from kubeiq.memory.signature import signature_of
from kubeiq.registries import lookup
from kubeiq.registries.nearest import Nearest, nearest
from tests.fake_registry import PUBLIC, FakeRegistry
from tests.test_api_tokens import member, sign_in
from tests.test_detectors import container, pod

HOST = "registry.example.test"
TAGS = ["1.26.2", "1.27.3", "1.27.3-alpine", "1.27.4", "2.0.0", "latest"]


@pytest.fixture
def registry(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[FakeRegistry]:
    fake = FakeRegistry(tmp_path)
    fake.install(monkeypatch)
    lookup._kept.clear()
    yield fake
    fake.close()
    lookup._kept.clear()


def look(*images: str) -> lookup.Found:
    return asyncio.run(lookup.look_up(list(images)))


# --- Which tag is nearest --------------------------------------------------------------------


@pytest.mark.parametrize(
    ("wanted", "tags", "expected"),
    [
        ("1.27.9", ["1.27.3", "1.27.4", "1.26.9", "2.0.0"], "1.27.4"),
        ("1.27.3", ["1.27.2", "1.27.4"], "1.27.4"),  # as close either way: the newer one
        ("1.99.9", ["1.26.9", "1.27.1", "1.27.4", "2.0.0"], "1.27.4"),
        ("1.25", ["1.24", "1.25.3", "1.25.9"], "1.25.9"),
        ("v1.2.3", ["1.2.3", "v1.2.2"], "1.2.3"),  # only the v is wrong
        ("1.27.9-alpine", ["1.27.8", "1.27.3-alpine", "1.27.8-slim"], "1.27.3-alpine"),
        ("3.12-alpine3.99", ["3.12-alpine3.20", "3.12", "3.11-alpine3.99"], "3.12-alpine3.20"),
        ("1.28.0-rc9", ["1.28.0-rc2", "1.28.0-rc10", "1.27.0"], "1.28.0-rc10"),
        ("0.4.9", ["0.4.2", "0.5.0"], "0.4.2"),
        ("lates", ["latest", "stable"], "latest"),
        ("1.27-alpne", ["1.27-alpine", "1.27"], "1.27-alpine"),
    ],
)
def test_the_nearest_tag(wanted: str, tags: list[str], expected: str) -> None:
    assert nearest(wanted, tags) == Nearest(expected, True)


@pytest.mark.parametrize(
    ("wanted", "tags", "expected"),
    [("3.0.0", ["1.9.0", "2.8.0", "2.9.1"], "2.9.1"), ("0.4.0", ["0.3.7", "0.2.0"], "0.3.7")],
)
def test_a_major_jump_is_never_the_answer(wanted: str, tags: list[str], expected: str) -> None:
    assert nearest(wanted, tags) == Nearest(expected, False)


@pytest.mark.parametrize(
    ("wanted", "tags"),
    [
        ("1.27.3", ["1.27.3", "1.27.4"]),  # it is there
        ("1.27.9-alpine", ["1.27.8", "1.27.8-slim"]),  # another flavour is another image
        ("1.27.9", ["1.27.9-rc1", "1.28.0-beta.2"]),  # nor is a test release a release
        ("test", ["latest"]),
        ("20240101", ["20240102"]),
        ("a1b2c3d", ["a1b2c3e", "f00dbab"]),
        ("latest", ["1.27.3"]),
        ("1.0", []),
    ],
)
def test_nothing_is_better_than_a_wrong_tag(wanted: str, tags: list[str]) -> None:
    assert nearest(wanted, tags) is None


# --- Image names -----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("image", "host", "path", "tag"),
    [
        ("nginx:9.9", "registry-1.docker.io", "library/nginx", "9.9"),
        ("nginx", "registry-1.docker.io", "library/nginx", "latest"),
        ("docker.io/nginx:1", "registry-1.docker.io", "library/nginx", "1"),
        ("team/app:1", "registry-1.docker.io", "team/app", "1"),
        ("ghcr.io/team/app:v1", "ghcr.io", "team/app", "v1"),
        ("ghcr.io:443/team/app:v1", "ghcr.io", "team/app", "v1"),
    ],
)
def test_names_are_read_as_a_node_reads_them(image: str, host: str, path: str, tag: str) -> None:
    assert lookup.parse(image) == (lookup.Repository(host, path), tag)


@pytest.mark.parametrize(
    "image",
    [
        "nginx@sha256:" + "a" * 64,
        "localhost/app:1",
        "localhost:5000/app:1",
        "registry.example.test:5000/app:1",
        "10.0.0.5/app:1",
        "169.254.169.254/latest/meta-data:1",
        "[::1]/app:1",
        "registry.example.test/../../admin:1",
        "registry.example.test/app?x=1:1",
        "registry.example.test/app#x:1",
        "user:pw@registry.example.test/app:1",
        "registry.example.test/" + "a/" * 200 + "a:1",
        "registry.example.test/app:1\r\nHost: x",
        "",
    ],
)
def test_names_that_are_never_looked_up(registry: FakeRegistry, image: str) -> None:
    assert lookup.parse(image) is None
    assert look(image) == lookup.Found([], [])
    assert not registry.connected


# --- Talking to a registry -------------------------------------------------------------------


def test_the_token_flow_on_docker_hub(registry: FakeRegistry) -> None:
    registry.list(TAGS)
    (found,) = look("nginx:1.27.9").tags
    assert (found.registry, found.tag, found.compatible) == ("docker.io", "1.27.4", True)
    assert found.read == len(TAGS) and found.complete
    first, token, second = registry.asked
    assert first[1] == "/v2/library/nginx/tags/list?n=1000" and "Authorization" not in first[2]
    assert token[0] == "auth.docker.io" and "Authorization" not in token[2]
    assert "scope=repository%3Alibrary%2Fnginx%3Apull" in token[1]
    assert second[2]["Authorization"] == "Bearer anonymous-token"
    # Asked again within minutes, the answer is the one from before.
    assert look("nginx:1.27.9").tags == [found] and len(registry.asked) == 3


def test_a_registry_cannot_widen_the_scope(registry: FakeRegistry) -> None:
    registry.list(TAGS, "app", HOST, realm="https://auth.example.test/token")
    listing = registry.routes[(HOST, "/v2/app/tags/list")]

    def greedy(request: Any) -> None:
        if request.headers.get("Authorization"):
            return listing(request)
        challenge = (
            'Bearer realm="https://auth.example.test/token",service="s",'
            'scope="repository:other/app:pull,push"'
        )
        request.answer(401, {}, {"WWW-Authenticate": challenge})

    registry.routes[(HOST, "/v2/app/tags/list")] = greedy
    assert look(f"{HOST}/app:1.27.9").tags[0].tag == "1.27.4"
    assert "scope=repository%3Aapp%3Apull" in registry.asked[1][1]


def test_every_page_is_read_up_to_a_limit(
    registry: FakeRegistry, monkeypatch: pytest.MonkeyPatch
) -> None:
    tags = [f"1.{minor}.0" for minor in range(30)]
    registry.list(tags, "app", HOST, token=None, page=10)
    (found,) = look(f"{HOST}/app:1.29.7").tags
    assert found.tag == "1.29.0" and found.read == 30 and found.complete
    assert len(registry.asked) == 3

    monkeypatch.setattr(lookup, "MAX_PAGES", 2)
    lookup._kept.clear()
    (found,) = look(f"{HOST}/app:1.29.7").tags
    assert found.read == 20 and not found.complete and found.tag == "1.19.0"


@pytest.mark.parametrize(
    "link",
    [
        "https://mirror.example.test/v2/app/tags/list?last=a",
        "http://registry.example.test/v2/app/tags/list?last=a",
        "/v2/other/tags/list?last=a",
        "/v2/app/tags/list?n=1000",  # the same page again
    ],
)
def test_the_next_page_stays_on_the_same_list(registry: FakeRegistry, link: str) -> None:
    registry.routes[(HOST, "/v2/app/tags/list")] = lambda r: r.answer(
        200, {"tags": ["1.0.1"]}, {"Link": f'<{link}>; rel="next"'}
    )
    assert look(f"{HOST}/app:1.0.9").tags[0].tag == "1.0.1"
    assert len(registry.asked) == 1


def test_a_failure_on_a_later_page_keeps_what_was_read(registry: FakeRegistry) -> None:
    def answer(request: Any) -> None:
        if "last" in request.query:
            return request.answer(429, {})
        link = '</v2/app/tags/list?last=1.0.1>; rel="next"'
        return request.answer(200, {"tags": ["1.0.1"]}, {"Link": link})

    registry.routes[(HOST, "/v2/app/tags/list")] = answer
    (found,) = look(f"{HOST}/app:1.0.9").tags
    assert found.tag == "1.0.1" and not found.complete


@pytest.mark.parametrize(
    ("status", "headers", "says"),
    [
        (401, {}, "asks for a sign-in"),
        (401, {"WWW-Authenticate": 'Basic realm="https://auth.example.test/"'}, "a sign-in"),
        (403, {}, "without a sign-in"),
        (404, {}, "does not have this repository"),
        (429, {}, "no more requests for now"),
        (500, {}, "answered 500"),
    ],
)
def test_a_registry_that_gives_no_list(
    registry: FakeRegistry, status: int, headers: dict[str, str], says: str
) -> None:
    registry.routes[(HOST, "/v2/app/tags/list")] = lambda r: r.answer(status, {}, headers)
    found = look(f"{HOST}/app:1.0")
    assert not found.tags and says in found.failures[0]
    look(f"{HOST}/app:1.0")
    assert len(registry.asked) == 1  # a refusal is remembered too


def test_a_token_that_does_not_help(registry: FakeRegistry) -> None:
    challenge = 'Bearer realm="https://auth.example.test/token"'
    registry.routes[(HOST, "/v2/app/tags/list")] = lambda r: r.answer(
        401, {}, {"WWW-Authenticate": challenge}
    )
    registry.routes[("auth.example.test", "/token")] = lambda r: r.answer(200, {"token": "abc"})
    assert "without a sign-in" in look(f"{HOST}/app:1").failures[0]
    assert len(registry.asked) == 3

    for body in ({"token": "a\r\nX-Evil: 1"}, {"token": 5}, {}, [], b"<html>"):
        lookup._kept.clear()
        registry.routes[("auth.example.test", "/token")] = lambda r, b=body: r.answer(200, b)
        assert look(f"{HOST}/app:1").failures


@pytest.mark.parametrize(
    "body", [b"not json", b"[]", b"[" * 100_000, b'{"tags": 5}', b'{"tags": null}']
)
def test_an_answer_that_is_not_a_list(registry: FakeRegistry, body: bytes) -> None:
    registry.routes[(HOST, "/v2/app/tags/list")] = lambda r: r.answer(200, body)
    found = look(f"{HOST}/app:1.0")
    assert found.failures or found.tags[0].tag is None


def test_tags_that_are_not_tags_are_dropped(registry: FakeRegistry) -> None:
    tags = ["1.0.1; rm -rf /", "1.0.2$(id)", "1.0.3\n", 7, "1.0.0"]
    registry.routes[(HOST, "/v2/app/tags/list")] = lambda r: r.answer(200, {"tags": tags})
    (found,) = look(f"{HOST}/app:1.0.9").tags
    assert found.tag == "1.0.0" and found.read == 1


def test_a_huge_answer_is_cut_off(registry: FakeRegistry, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(lookup, "MAX_BYTES", 100_000)
    huge = json.dumps({"tags": ["1.0.1"] * 100_000}).encode()
    registry.routes[(HOST, "/v2/app/tags/list")] = lambda r: r.answer(200, huge)
    assert "too large" in look(f"{HOST}/app:1.0").failures[0]


def test_a_slow_answer_is_cut_off(registry: FakeRegistry, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(lookup, "SCAN_SECONDS", 0.6)
    registry.routes[(HOST, "/v2/slow/tags/list")] = lambda r: r.drip(5)
    registry.list(TAGS, "app", HOST, token=None)
    started = time.monotonic()
    found = look(f"{HOST}/slow:1.0", f"{HOST}/app:1.0")
    assert time.monotonic() - started < 2.5
    assert len(found.failures) == 2 and all("too long" in f for f in found.failures)
    # The time ran out on the first image: the second is not remembered as failing.
    assert look(f"{HOST}/app:1.27.9").tags


def test_only_a_few_images_per_scan(registry: FakeRegistry) -> None:
    for number in range(9):
        registry.list(TAGS, f"app{number}", HOST, token=None)
    found = look(*(f"{HOST}/app{n}:1.27.9" for n in range(9)))
    assert len(found.tags) == lookup.MAX_IMAGES == len(registry.asked)


# --- Where KubeiQ refuses to go --------------------------------------------------------------

INTERNAL = [
    "10.0.0.5",
    "192.168.1.1",
    "127.0.0.1",
    "169.254.169.254",
    "100.64.0.1",
    "168.63.129.16",
    "0.0.0.0",  # noqa: S104 - refused, not listened on
    "224.0.0.1",
    "::1",
    "fd00:ec2::254",
    "fe80::1",
    "::ffff:10.0.0.5",
    "64:ff9b::a9fe:a9fe",
    "2002:0a00:0005::1",
]


@pytest.mark.parametrize("address", INTERNAL)
def test_a_registry_on_an_internal_address(registry: FakeRegistry, address: str) -> None:
    registry.list(TAGS, "app", HOST, token=None)
    registry.addresses[HOST] = [PUBLIC, address]  # one bad answer among good ones is enough
    assert "not a public address" in look(f"{HOST}/app:1.27.9").failures[0]
    assert not registry.connected


def test_public_addresses_are_public() -> None:
    import ipaddress

    for address in (PUBLIC, "2606:4700::1111", "64:ff9b::5db8:d70e"):
        assert public_https.is_public(ipaddress.ip_address(address)), address


@pytest.mark.parametrize(
    "realm",
    [
        "http://auth.example.test/token",
        "https://auth.example.test:8443/token",
        "https://10.0.0.5/token",
        "https://localhost/token",
        "https://user:pw@auth.example.test/token",
        "https://auth.example.test/token?next=https://10.0.0.5",
        "file:///etc/passwd",
        "https://internal.example.test/token",
    ],
)
def test_a_token_service_that_is_not_public(registry: FakeRegistry, realm: str) -> None:
    registry.addresses["internal.example.test"] = ["10.0.0.5"]
    registry.routes[(HOST, "/v2/app/tags/list")] = lambda r: r.answer(
        401, {}, {"WWW-Authenticate": f'Bearer realm="{realm}",service="s"'}
    )
    found = look(f"{HOST}/app:1.0")
    assert not found.tags and found.failures
    assert registry.connected == [PUBLIC]  # the registry, and nothing after it


def test_a_redirect_to_another_public_registry(registry: FakeRegistry) -> None:
    """registry.k8s.io answers like this."""
    registry.list(TAGS, "mirror/app", "mirror.example.test", token=None)
    registry.routes[(HOST, "/v2/app/tags/list")] = lambda r: r.answer(
        307, {}, {"Location": "https://mirror.example.test/v2/mirror/app/tags/list?n=1000"}
    )
    assert look(f"{HOST}/app:1.27.9").tags[0].tag == "1.27.4"


def test_a_token_is_not_carried_to_another_server(registry: FakeRegistry) -> None:
    registry.list(TAGS, "app", "mirror.example.test", token=None)
    registry.list(TAGS, "app", HOST, realm="https://auth.example.test/token")
    signed_in = registry.routes[(HOST, "/v2/app/tags/list")]

    def moved(request: Any) -> None:
        if not request.headers.get("Authorization"):
            return signed_in(request)
        where = "https://mirror.example.test/v2/app/tags/list"
        return request.answer(302, {}, {"Location": where})

    registry.routes[(HOST, "/v2/app/tags/list")] = moved
    assert look(f"{HOST}/app:1.27.9").tags
    assert registry.asked[-1][0] == "mirror.example.test"
    assert "Authorization" not in registry.asked[-1][2]


@pytest.mark.parametrize(
    "location",
    [
        "http://mirror.example.test/v2/app/tags/list",
        "https://169.254.169.254/latest/meta-data/",
        "https://internal.example.test/",
        "https://mirror.example.test:6443/",
        "",
    ],
)
def test_a_redirect_to_an_unchecked_place(registry: FakeRegistry, location: str) -> None:
    registry.addresses["internal.example.test"] = ["10.0.0.5"]
    registry.routes[(HOST, "/v2/app/tags/list")] = lambda r: r.answer(
        302, {}, {"Location": location}
    )
    found = look(f"{HOST}/app:1.0")
    assert not found.tags and found.failures
    assert set(registry.connected) == {PUBLIC} and len(registry.connected) <= 5


def test_the_checked_address_is_the_one_connected_to(
    registry: FakeRegistry, monkeypatch: pytest.MonkeyPatch
) -> None:
    """DNS rebinding: the name is public when it is checked and internal a moment later."""
    import ipaddress

    registry.list(TAGS, "app", HOST, token=None)
    answers = iter([PUBLIC, "10.0.0.5"])
    monkeypatch.setattr(addresses, "resolve", lambda url: [ipaddress.ip_address(next(answers))])
    assert look(f"{HOST}/app:1.27.9").tags
    assert registry.connected == [PUBLIC]
    assert next(answers) == "10.0.0.5"  # the name was looked up once


def test_the_certificate_must_be_for_the_name(registry: FakeRegistry) -> None:
    registry.addresses["other.example.test"] = [PUBLIC]
    assert "could not be reached" in look("other.example.test/app:1.0").failures[0]
    assert not registry.asked


# --- From the evidence to the fix ------------------------------------------------------------


def broken(image: str, *others: Any) -> EvidenceBundle:
    waiting = container(
        name="web",
        state="waiting",
        reason="ImagePullBackOff",
        image=image,
        message="manifest unknown: manifest unknown",
    )
    pods = [pod(containers=[waiting]), *others]
    return EvidenceBundle(scope=Scope(cluster_id="test"), collected_at=datetime.now(UTC), pods=pods)


def near(**kw: Any) -> NearbyTag:
    values: dict[str, Any] = {
        "image": "nginx:1.27.9",
        "registry": "docker.io",
        "repository": "library/nginx",
        "wanted": "1.27.9",
        "read": 6,
        "complete": True,
        "tag": "1.27.4",
        "compatible": True,
    }
    return NearbyTag(**(values | kw))


def test_only_missing_tags_without_a_running_sibling_are_asked_about() -> None:
    assert unknown_tags(broken("nginx:1.27.9")) == ["nginx:1.27.9"]
    sibling = pod(name="ok", containers=[container(image="nginx:1.27.1", state="running")])
    assert unknown_tags(broken("nginx:1.27.9", sibling)) == []
    denied = broken("nginx:1.27.9")
    denied.pods[0].containers[0].message = "unauthorized: authentication required"
    assert unknown_tags(denied) == []


def test_the_fix_says_it_is_a_suggestion() -> None:
    bundle = broken("nginx:1.27.9")
    (plain,) = detect_image_pull(bundle)
    bundle.nearby_tags = [near()]
    (finding,) = detect_image_pull(bundle)
    assert "=nginx:1.27.4 " in finding.commands[0]
    assert "exists in docker.io" in (finding.fix or "") and "suggestion" in (finding.fix or "")
    # The same problem as before the lookup was on: Team Memory finds it again.
    assert finding.cause == plain.cause
    (before,), (after,) = correlate([plain]), correlate([finding])
    assert signature_of(before) == signature_of(after)

    diagnosis = from_rules(after, bundle)
    assert diagnosis.fix_steps == [finding.fix]
    assert any(p.title == "What the registry says" for p in diagnosis.proof)
    # An alert or a list shows the command alone, so there it does not pretend to know.
    assert diagnosis.short_fix and "nginx:'<existing-tag>'" not in diagnosis.short_fix
    assert "=nginx:<existing-tag> " in diagnosis.short_fix


def test_slack_says_it_too() -> None:
    bundle = broken("nginx:1.27.9")
    bundle.nearby_tags = [near()]
    (incident,) = correlate(detect_image_pull(bundle))
    found = DiagnosisReport(
        cluster_id="c",
        namespace=None,
        healthy=False,
        diagnoses=[from_rules(incident, bundle)],
        duration_seconds=1,
    )
    now = datetime.now(UTC)
    row = Investigation(id="i", cluster_id="c", created_at=now, started_at=now)
    text = incident_report.build(row, found, "staging", {}, now).slack
    assert "This is a suggestion" in text and "nginx:1.27.4" in text


def test_another_major_version_stays_out_of_the_command() -> None:
    bundle = broken("nginx:3.0.0")
    bundle.nearby_tags = [near(image="nginx:3.0.0", wanted="3.0.0", tag="2.0.0", compatible=False)]
    (finding,) = detect_image_pull(bundle)
    assert "<existing-tag>" in finding.commands[0] and "2.0.0" not in finding.commands[0]
    assert "different major version" in (finding.fix or "")
    assert finding.change is not None and finding.change.suggested is None  # type: ignore[union-attr]


def test_apply_fix_asks_and_never_decides() -> None:
    bundle = broken("nginx:1.27.9")

    bundle.nearby_tags = [near()]
    (finding,) = detect_image_pull(bundle)
    change = finding.change
    assert change is not None and change.type == "image"
    assert change.image is None and change.suggested == "1.27.4"
    asked = plan.ask(change)
    assert asked is not None and asked.value == "1.27.4" and "suggestion" in asked.hint
    live = {"spec": {"template": {"spec": {"containers": [{"name": "web", "image": change.was}]}}}}
    with pytest.raises(plan.PlanError):  # nothing is set until a person sends a tag
        plan.plan(change, live, None)
    assert plan.plan(change, live, "1.27.3").edits[0].after == "nginx:1.27.3"

    odd = change.model_copy(update={"suggested": "1.0 --all"})
    again = plan.ask(odd)
    assert again is not None and again.value is None


def diagnosed(monkeypatch: pytest.MonkeyPatch, on: bool) -> tuple[Any, list[ProgressEvent]]:
    events: list[ProgressEvent] = []

    async def collect(*args: Any) -> EvidenceBundle:
        return broken("nginx:1.27.9")

    async def progress(event: ProgressEvent) -> None:
        events.append(event)

    monkeypatch.setattr(agent_service, "collect_evidence", collect)
    settings = Settings(registry_lookup=on)
    scope = Scope(cluster_id="test")
    report = asyncio.run(
        agent_service.diagnose(ApiClient(), scope, settings, None, on_progress=progress)
    )
    return report, events


def test_a_scan_asks_only_when_it_is_allowed(
    registry: FakeRegistry, monkeypatch: pytest.MonkeyPatch
) -> None:
    registry.list(TAGS)
    report, events = diagnosed(monkeypatch, on=False)
    assert not registry.connected and "<existing-tag>" in report.diagnoses[0].commands[0]
    assert "registry" not in {e.step for e in events}

    report, events = diagnosed(monkeypatch, on=True)
    assert "nginx:1.27.4" in report.diagnoses[0].commands[0]
    assert [e.status for e in events if e.step == "registry"] == ["started", "completed"]


def test_a_scan_does_not_depend_on_the_registry(
    registry: FakeRegistry, monkeypatch: pytest.MonkeyPatch
) -> None:
    registry.addresses.clear()  # no way out: an air-gapped install that turned it on
    report, events = diagnosed(monkeypatch, on=True)
    assert "<existing-tag>" in report.diagnoses[0].commands[0]
    assert events[-3].status == "failed" and "docker.io did not answer" in str(events[-3].detail)


# --- The switch ------------------------------------------------------------------------------


def test_the_switch_is_the_admins_and_off_by_default(client: TestClient) -> None:
    path = "/api/v1/settings/registry-lookup"
    assert client.get(path).json() == {"enabled": False}
    member(client, "vera", ["shop"], role="editor")
    vera = sign_in(client, "vera", "vera-password")
    assert vera.get(path).status_code == 403
    assert vera.put(path, json={"enabled": True}).status_code == 403
    assert client.put(path, json={"enabled": True}).json() == {"enabled": True}
    assert client.get(path).json() == {"enabled": True}
    (event,) = client.get("/api/v1/audit", params={"limit": 1}).json()
    assert (event["action"], event["detail"]) == ("settings.registry_lookup", "on")
