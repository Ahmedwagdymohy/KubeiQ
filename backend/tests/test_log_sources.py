"""Log sources (ADR 0056): saving one, asking it, and what a diagnosis makes of earlier logs.

The store is ``tests/fake_logstore.py``, a real HTTP server on 127.0.0.1 that understands the
queries, so everything here goes through KubeiQ's own HTTP client.
"""

import asyncio
import ipaddress
import json
import time
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy import select

from kubeiq.agent import service as agent_service
from kubeiq.agent.evidence import resolve
from kubeiq.collectors.models import (
    ContainerSnapshot,
    EvidenceBundle,
    JobSnapshot,
    LogExcerpt,
    PodSnapshot,
    Scope,
)
from kubeiq.core import addresses
from kubeiq.core.config import Settings
from kubeiq.db.models import LogSource
from kubeiq.db.session import get_sessionmaker
from kubeiq.detectors.correlate import correlate
from kubeiq.detectors.registry import run_detectors
from kubeiq.logsources import evidence, http, queries, service
from kubeiq.logsources.models import DEFAULT_FIELDS, HistoryQuery
from tests.fake_logstore import LogStore, selector, serve
from tests.test_settings import KUBECONFIG

CLUSTER = "upload:staging/staging"
SOURCES = "/api/v1/settings/log-sources"
NOW = datetime.now(UTC).replace(microsecond=0)
SECOND = 1_000_000_000


def ns(moment: datetime) -> int:
    return int(moment.timestamp()) * SECOND


def loki_labels(
    pod: str = "web-1", namespace: str = "shop", container: str = "app"
) -> dict[str, str]:
    return {"namespace": namespace, "pod": pod, "container": container}


def es_labels(
    pod: str = "web-1", namespace: str = "shop", container: str = "app"
) -> dict[str, str]:
    return {
        "kubernetes.namespace_name": namespace,
        "kubernetes.pod_name": pod,
        "kubernetes.container_name": container,
    }


@pytest.fixture
def loki() -> Iterator[LogStore]:
    with serve(LogStore(kind="loki")) as store:
        yield store


@pytest.fixture
def elastic() -> Iterator[LogStore]:
    with serve(LogStore(kind="elasticsearch")) as store:
        yield store


def body(store: LogStore, **more: Any) -> dict[str, Any]:
    kind = "loki" if store.kind == "loki" else "elasticsearch"
    # One named cluster: the only source that needs no cluster label.
    return {"name": "main", "kind": kind, "url": store.url, "clusters": [CLUSTER]} | more


def add(client: TestClient, store: LogStore, **more: Any) -> dict[str, Any]:
    response = client.post(SOURCES, json=body(store, **more))
    assert response.status_code == 201, response.text
    saved: dict[str, Any] = response.json()
    return saved


def member(
    client: TestClient, name: str = "vera", namespaces: tuple[str, ...] = ("shop",)
) -> TestClient:
    """Someone who may read the given namespaces of the cluster, signed in."""
    client.post("/api/v1/settings/kubeconfigs", json={"name": "staging", "content": KUBECONFIG})
    user = client.post("/api/v1/users", json={"username": name, "password": f"{name}-pass-1"})
    client.post(
        "/api/v1/projects",
        json={
            "name": f"Project {name}",
            "scopes": [{"cluster_id": CLUSTER, "namespaces": list(namespaces)}],
            "members": [{"user_id": user.json()["id"], "role": "viewer"}],
        },
    )
    signed_in = TestClient(client.app)
    signed_in.post("/api/v1/auth/login", json={"username": name, "password": f"{name}-pass-1"})
    return signed_in


# ---------- Settings ----------


def test_a_source_is_saved_with_its_secret_encrypted_and_never_given_back(
    client: TestClient, loki: LogStore
) -> None:
    saved = add(client, loki, auth="bearer", secret="s3cr3t-token-value", tenant="team-a")  # noqa: S106
    assert saved["secret_set"] is True and "secret" not in saved
    assert saved["fields"] == DEFAULT_FIELDS["loki"].model_dump()
    assert saved["clusters"] == [CLUSTER] and saved["tenant"] == "team-a"

    listed = client.get(SOURCES).json()
    assert [s["name"] for s in listed] == ["main"]
    assert "s3cr3t-token-value" not in json.dumps(listed)

    async def stored() -> str:
        async with get_sessionmaker()() as session:
            row = (await session.execute(select(LogSource))).scalar_one()
            return str(row.secret)

    assert "s3cr3t-token-value" not in asyncio.run(stored())
    activity = client.get("/api/v1/audit").json()
    records = activity["items"] if isinstance(activity, dict) else activity
    entry = next(r for r in records if r["action"] == "settings.log_source.add")
    assert entry["target"] == "main" and "s3cr3t" not in json.dumps(entry)


def test_only_admins_reach_the_settings_and_never_with_an_api_token(
    client: TestClient, loki: LogStore
) -> None:
    vera = member(client)
    assert vera.get(SOURCES).status_code == 403
    assert vera.post(SOURCES, json=body(loki)).status_code == 403
    assert vera.post(f"{SOURCES}/test", json={"source": body(loki)}).status_code == 403

    token = client.post("/api/v1/me/tokens", json={"name": "ci"}).json()["token"]
    with_token = TestClient(client.app, headers={"Authorization": f"Bearer {token}"})
    assert with_token.post(SOURCES, json=body(loki)).status_code == 403
    assert with_token.post(f"{SOURCES}/test", json={"source": body(loki)}).status_code == 403
    assert loki.requests == []


def test_a_saved_secret_stays_with_the_host_it_was_saved_for(
    client: TestClient, loki: LogStore
) -> None:
    saved = add(client, loki, auth="basic", username="reader", secret="pass-one")  # noqa: S106
    url = f"{SOURCES}/{saved['id']}"
    # The same host, another setting: the secret is kept.
    kept = client.put(url, json=body(loki, auth="basic", username="reader", tenant="team-b"))
    assert kept.status_code == 200 and kept.json()["secret_set"] is True

    with serve(LogStore()) as other:
        moved = client.put(url, json=body(other, auth="basic", username="reader"))
        assert moved.status_code == 422 and "again" in moved.json()["detail"]
        tried = client.post(
            f"{SOURCES}/test",
            json={"id": saved["id"], "source": body(other, auth="basic", username="reader")},
        )
        assert tried.json()["ok"] is False and "again" in tried.json()["message"]
        assert other.requests == []
    # Another way to sign in needs it again too.
    switched = client.put(url, json=body(loki, auth="bearer"))
    assert switched.status_code == 422


@pytest.mark.parametrize(
    ("url", "says"),
    [
        ("http://169.254.169.254/latest", "not an address a log store can be at"),
        ("http://[fd00:ec2::254]", "not an address a log store can be at"),
        ("http://0.0.0.0:3100", "not an address a log store can be at"),
        ("http://user:pass@127.0.0.1:3100", "their own fields"),
        ("http://127.0.0.1:3100/?x=1", "without ? or #"),
        ("ftp://127.0.0.1", "https:// or http://"),
        ("127.0.0.1:3100", "https:// or http://"),
        ("http://127.0.0.1:99999", "not valid"),
        ("http://no such host", "not valid"),
    ],
)
def test_an_address_no_log_store_can_be_at_is_refused(
    client: TestClient, url: str, says: str
) -> None:
    response = client.post(
        SOURCES, json={"name": "main", "kind": "loki", "url": url, "clusters": [CLUSTER]}
    )
    assert response.status_code == 422, response.text
    assert says in response.json()["detail"]
    tested = client.post(
        f"{SOURCES}/test",
        json={"source": {"name": "x", "kind": "loki", "url": url, "clusters": [CLUSTER]}},
    )
    assert tested.json()["ok"] is False and says in tested.json()["message"]


def test_a_name_that_leads_to_a_metadata_address_is_refused_before_any_request(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(addresses, "resolve", lambda url: [ipaddress.ip_address("169.254.169.254")])
    with pytest.raises(http.SourceError, match="not an address"):
        http.call("GET", "http://logs.example.com", "/x", {}, seconds=2, max_bytes=100)


@pytest.mark.parametrize(
    "bad",
    [
        {"fields": {"namespace": "namespace", "pod": 'pod"} or {x="', "container": "c"}},
        {"fields": {"namespace": "kubernetes.namespace", "pod": "pod", "container": "c"}},
        {"cluster_field": 'c"}', "cluster_value": "prod"},
        {"cluster_value": "prod"},  # a value with no label
        {"cluster_values": {CLUSTER: "prod"}},
        {"cluster_field": "cluster", "cluster_values": {CLUSTER: "pr\nod"}},
        {"tenant": "a\r\nX-Injected: 1"},
        {"auth": "basic", "secret": "x"},  # no username
        {"auth": "basic", "username": "a:b", "secret": "x"},
        {"name": "  "},
        {"kind": "splunk"},
    ],
)
def test_names_that_would_end_up_in_a_query_or_a_header_are_checked(
    client: TestClient, loki: LogStore, bad: dict[str, Any]
) -> None:
    assert client.post(SOURCES, json=body(loki, **bad)).status_code == 422


def test_a_token_with_a_line_break_is_refused(client: TestClient, loki: LogStore) -> None:
    response = client.post(SOURCES, json=body(loki, auth="bearer", secret="abc\r\nHost: evil"))  # noqa: S106
    assert response.status_code == 422


@pytest.mark.parametrize("index", ["_all", "-logs", "logs/_search", "logs?x", "Logs", "a b"])
def test_an_index_that_is_not_a_plain_pattern_is_refused(
    client: TestClient, elastic: LogStore, index: str
) -> None:
    assert client.post(SOURCES, json=body(elastic, index=index)).status_code == 422


# ---------- Test ----------


def try_out(client: TestClient, store: LogStore, **more: Any) -> dict[str, Any]:
    result: dict[str, Any] = client.post(
        f"{SOURCES}/test", json={"source": body(store, **more)}
    ).json()
    return result


def test_the_test_button_says_plainly_what_failed(client: TestClient, loki: LogStore) -> None:
    assert "no logs from the last 24 hours" in try_out(client, loki)["message"]

    loki.add(ns(NOW), "hello", app="web", namespace="shop", instance="web-1")
    missing = try_out(client, loki)
    assert missing["ok"] is False
    assert "no label pod or container" in missing["message"]
    assert "app, instance, namespace" in missing["detail"]

    fits = try_out(
        client, loki, fields={"namespace": "namespace", "pod": "instance", "container": "app"}
    )
    assert fits == {
        "ok": True,
        "message": "Loki answered and has these labels",
        "detail": None,
        "warning": None,
    }

    loki.authorization = "Bearer right"
    wrong = try_out(client, loki, auth="bearer", secret="wrong")  # noqa: S106
    assert "refused the sign-in (401)" in wrong["message"]
    assert "wrong" not in json.dumps(wrong).replace("wrong credentials", "")

    loki.authorization, loki.tenant = None, "team-a"
    assert "needs the tenant ID" in try_out(client, loki)["message"]

    loki.tenant, loki.raw = None, b"<html>Grafana</html>"
    assert "not one Loki gives" in try_out(client, loki)["message"]

    loki.raw, loki.status = None, 503
    down = try_out(client, loki)
    assert "answered with an error (503)" in down["message"] and down["detail"] == "it failed"


def test_the_test_button_on_a_port_nobody_listens_on(client: TestClient) -> None:
    with serve(LogStore()) as gone:
        url = gone.url
    result = client.post(
        f"{SOURCES}/test",
        json={"source": {"name": "x", "kind": "loki", "url": url, "clusters": [CLUSTER]}},
    ).json()
    assert result == {
        "ok": False,
        "message": "It could not be reached. Check the address and the port",
        "detail": None,
        "warning": None,
    }


def test_the_test_button_for_documents(client: TestClient, elastic: LogStore) -> None:
    assert "has no documents from the last 24 hours" in try_out(client, elastic)["message"]
    elastic.add(ns(NOW), "hello", **{"k8s.pod": "web-1", "k8s.ns": "shop"})
    missing = try_out(client, elastic)
    assert "no field kubernetes.namespace_name" in missing["message"]
    assert "k8s.ns" in missing["detail"]
    fields = {"namespace": "k8s.ns", "pod": "k8s.pod", "container": "k8s.pod"}
    assert try_out(client, elastic, fields=fields)["ok"] is True
    assert elastic.requests[-1].path == "/logstash-*/_search"


def test_a_redirect_is_not_followed_and_the_secret_goes_nowhere_else(
    client: TestClient, loki: LogStore
) -> None:
    with serve(LogStore()) as elsewhere:
        loki.redirect_to = elsewhere.url
        result = try_out(client, loki, auth="bearer", secret="only-for-loki")  # noqa: S106
        assert result["ok"] is False and "redirects elsewhere" in result["message"]
        assert elsewhere.requests == []
    assert loki.requests[0].headers["authorization"] == "Bearer only-for-loki"


# ---------- The queries KubeiQ writes ----------


def a_query(**more: Any) -> HistoryQuery:
    base = {"namespace": "shop", "pod": "web-1", "container": "app"}
    return HistoryQuery(**(base | {"start": NOW - timedelta(hours=1), "end": NOW} | more))


def test_a_logql_string_cannot_be_ended_from_inside() -> None:
    assert queries.logql_string('a"b\\c\nd') == '"a\\"b\\\\c\\nd"'
    source = queries.Source(
        kind="loki",
        fields=DEFAULT_FIELDS["loki"],
        cluster_field="cluster",
        cluster_value='prod"} |= "x',
    )
    written = queries.loki_selector(source, a_query())
    # The fake store reads it back as four plain matchers: the value stayed a value.
    assert selector(written) == [
        ("namespace", "=", "shop"),
        ("pod", "=", "web-1"),
        ("container", "=", "app"),
        ("cluster", "=", 'prod"} |= "x'),
    ]


def test_a_label_name_from_the_database_is_checked_again() -> None:
    fields = DEFAULT_FIELDS["loki"].model_copy(update={"pod": 'pod="x"} or {y'})
    with pytest.raises(ValueError, match="not a Loki label"):
        queries.loki_selector(queries.Source(kind="loki", fields=fields), a_query())


@pytest.mark.parametrize(
    "bad",
    [
        {"pod": 'web-1"} or {namespace="bank'},
        {"pod": "web-1\n"},
        {"pod": "../x"},
        {"namespace": "shop,bank"},
        {"namespace": "*"},
        {"container": "app|other"},
        {"start": NOW, "end": NOW - timedelta(hours=1)},
        {"start": NOW - timedelta(days=90)},
        {"limit": 100_000},
    ],
)
def test_what_is_asked_about_must_be_a_real_name_and_a_real_range(bad: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        a_query(**bad)


def test_a_document_query_is_data_not_text() -> None:
    source = queries.Source(
        kind="elasticsearch", fields=DEFAULT_FIELDS["elasticsearch"], index="logs-*,app-*"
    )
    written = queries.search_body(source, a_query())
    assert written["size"] == 501 and written["sort"] == [{"@timestamp": {"order": "desc"}}]
    pod = written["query"]["bool"]["filter"][1]["bool"]["should"]
    assert pod == [
        {"term": {"kubernetes.pod_name": "web-1"}},
        {"term": {"kubernetes.pod_name.keyword": "web-1"}},
    ]
    request = queries.search_request(source, written)
    assert request.method == "POST" and request.path.startswith("/logs-*,app-*/_search?")


# ---------- History for the log view ----------


def history(browser: TestClient, **more: Any) -> Any:
    params = {"cluster_id": CLUSTER, "namespace": "shop", "pod": "web-1", "container": "app"}
    return browser.get("/api/v1/logs/history", params=params | more)


def test_history_needs_the_logs_permission_and_is_checked_before_the_store_is_asked(
    client: TestClient, loki: LogStore
) -> None:
    add(client, loki)
    loki.add(ns(NOW) - 5 * SECOND, "a line in the bank", **loki_labels(namespace="bank"))
    loki.add(ns(NOW) - 5 * SECOND, "a line in the shop", **loki_labels())
    vera = member(client)

    assert history(vera, namespace="bank").status_code == 403
    assert loki.requests == []
    shop = history(vera)
    assert shop.status_code == 200, shop.text
    assert [line.split(" ", 1)[1] for line in shop.json()["lines"]] == ["a line in the shop"]
    assert shop.json()["source"] == "main" and shop.json()["kind"] == "loki"
    assert "url" not in shop.json()

    covered = vera.get("/api/v1/logs/coverage", params={"cluster_id": CLUSTER}).json()
    assert covered == {"covered": True, "name": "main", "kind": "loki"}
    other = vera.get("/api/v1/logs/coverage", params={"cluster_id": "upload:other/other"})
    assert other.status_code == 403


def test_history_is_read_on_the_same_terms_as_a_live_log(
    client: TestClient, loki: LogStore
) -> None:
    """Like ``GET /manager/logs``: the ``logs`` permission, the lines as they were written
    (redaction is for what goes to a model), and no record in Activity, which lists changes
    and sign-ins and not what was read."""
    add(client, loki)
    loki.add(ns(NOW) - 5 * SECOND, "connecting with password=hunter2secret", **loki_labels())
    vera = member(client)

    def activity() -> list[Any]:
        listed = client.get("/api/v1/audit").json()
        return listed["items"] if isinstance(listed, dict) else listed

    before = activity()
    shop = history(vera)
    assert [line.split(" ", 1)[1] for line in shop.json()["lines"]] == [
        "connecting with password=hunter2secret"
    ]
    assert history(vera, namespace="bank").status_code == 403
    assert [r["action"] for r in activity()] == [r["action"] for r in before]


def test_lines_are_never_missing_between_the_ones_shown(client: TestClient, loki: LogStore) -> None:
    # Loki over its limit: every warning of the hour, and only the last of the lines between.
    add(client, loki)
    loki.uneven = True
    base = ns(NOW) - 1800 * SECOND
    for i in range(300):
        level = "warn" if i % 10 == 0 else "info"
        loki.add(base + i * SECOND, f"line {i}", **loki_labels(), detected_level=level)
    loki.add(base + 299 * SECOND + 5, "the crash", **loki_labels(), detected_level="error")

    found = history(client, limit=100).json()
    text = [line.split(" ", 1)[1] for line in found["lines"]]
    assert found["truncated"] is True
    assert text[-1] == "the crash" and len(text) > 50
    numbers = [int(line.split()[1]) for line in text[:-1]]
    assert numbers == list(range(numbers[0], 300))  # the newest, with none left out
    assert 1 < len(loki.requests) <= 4

    loki.requests.clear()
    assert len(history(client, limit=2000).json()["lines"]) == 301  # under the limit: one request
    assert len(loki.requests) == 1


def test_history_is_the_newest_lines_oldest_first_with_kubernetes_timestamps(
    client: TestClient, loki: LogStore
) -> None:
    add(client, loki, auth="basic", username="reader", secret="pw", tenant="team-a")  # noqa: S106
    loki.authorization, loki.tenant = "Basic cmVhZGVyOnB3", "team-a"
    base = ns(NOW) - 600 * SECOND
    for i in range(30):
        loki.add(base + i * SECOND + 123, f"line {i}", **loki_labels())
    loki.add(base, "another pod", **loki_labels(pod="web-2"))
    loki.add(base - 7200 * SECOND, "too old", **loki_labels())

    found = history(client, limit=10)
    assert found.status_code == 200, found.text
    lines = found.json()["lines"]
    assert [line.split(" ", 1)[1] for line in lines] == [f"line {i}" for i in range(20, 30)]
    assert found.json()["truncated"] is True
    stamp = lines[0].split(" ", 1)[0]
    assert stamp.endswith(".000000123Z") and datetime.fromisoformat(stamp[:19])
    asked = loki.requests[-1]
    assert asked.path == "/loki/api/v1/query_range" and asked.query["direction"] == "backward"
    assert asked.query["limit"] == "11"
    assert selector(asked.query["query"]) == [
        ("namespace", "=", "shop"),
        ("pod", "=", "web-1"),
        ("container", "=", "app"),
    ]

    whole_day = history(client, last="24h", limit=2000).json()
    assert len(whole_day["lines"]) == 31 and whole_day["truncated"] is False


@pytest.mark.parametrize("keyword_only", [False, True])
def test_history_from_documents(client: TestClient, elastic: LogStore, keyword_only: bool) -> None:
    elastic.keyword_only = keyword_only
    add(client, elastic, index="logs-*", auth="bearer", secret="tok")  # noqa: S106
    elastic.authorization = "Bearer tok"
    base = ns(NOW) - 60 * SECOND
    elastic.add(base, "first", **es_labels())
    elastic.add(base + SECOND, "second", **es_labels())
    elastic.add(base, "the sidecar", **es_labels(container="proxy"))
    elastic.add(base, "a longer name", **es_labels(pod="web-10"))
    elastic.add(base, "another namespace", **es_labels(namespace="bank"))

    found = history(client)
    assert found.status_code == 200, found.text
    assert [line.split(" ", 1)[1] for line in found.json()["lines"]] == ["first", "second"]
    assert elastic.requests[-1].path == "/logs-*/_search"
    assert elastic.requests[-1].method == "POST"


def test_a_store_that_holds_several_clusters_is_asked_for_one(
    client: TestClient, loki: LogStore
) -> None:
    add(client, loki, cluster_field="cluster", cluster_value="staging", clusters=[CLUSTER])
    at = ns(NOW) - 5 * SECOND
    loki.add(at, "from staging", cluster="staging", **loki_labels())
    loki.add(at, "from production", cluster="production", **loki_labels())
    lines = history(client).json()["lines"]
    assert [line.split(" ", 1)[1] for line in lines] == ["from staging"]
    # It covers only the cluster it names.
    assert history(client, cluster_id="upload:other/other").status_code == 404


def test_the_source_that_names_a_cluster_wins_over_the_one_for_all(
    client: TestClient, loki: LogStore
) -> None:
    add(client, loki, name="everything", clusters=[], cluster_field="cluster")
    with serve(LogStore()) as own:
        add(client, own, name="staging only", clusters=[CLUSTER])
        own.add(ns(NOW) - SECOND, "from its own store", **loki_labels())
        assert history(client).json()["source"] == "staging only"
    assert loki.requests == []


def test_history_without_a_source_and_with_a_store_that_fails(
    client: TestClient, loki: LogStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert history(client).status_code == 404
    add(client, loki, auth="bearer", secret="tok-123456")  # noqa: S106
    assert history(client, pod="Web_1").status_code == 422
    assert loki.requests == []

    loki.status = 500
    failed = history(client)
    assert failed.status_code == 502
    assert failed.json()["detail"] == "main: Loki answered with an error (500)"

    loki.status, loki.raw = None, b"x" * 200_000
    monkeypatch.setattr(service, "MAX_BYTES", 100_000)
    assert "too large" in history(client).json()["detail"]


def test_a_store_that_does_not_answer_is_given_up_on(
    client: TestClient, loki: LogStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    add(client, loki)
    monkeypatch.setattr(service, "SECONDS", 0.3)
    monkeypatch.setattr(loki, "answer", lambda request: (time.sleep(1.5), (200, {}, b"{}"))[1])
    started = time.monotonic()
    slow = history(client)
    assert slow.status_code == 502 and "too long" in slow.json()["detail"]
    assert time.monotonic() - started < 1.4


# ---------- Cluster Doctor ----------

SCOPE = Scope(cluster_id=CLUSTER, namespace="shop")
STARTED = NOW - timedelta(minutes=2)


def crashing_pod(name: str = "payment-7f9c-abcde") -> PodSnapshot:
    return PodSnapshot(
        ref=f"Pod/shop/{name}",
        name=name,
        namespace="shop",
        phase="Running",
        owner="ReplicaSet/payment-7f9c",
        labels={"app": "payment", "pod-template-hash": "7f9c"},
        unhealthy=True,
        containers=[
            ContainerSnapshot(
                name="app",
                image="shop/payment:1.0",
                state="waiting",
                reason="CrashLoopBackOff",
                restart_count=4,
                last_exit_code=1,
                last_reason="Error",
                started_at=STARTED,
            )
        ],
    )


def lost_previous(pod: PodSnapshot) -> LogExcerpt:
    return LogExcerpt(
        ref=f"{pod.ref}/app",
        pod=pod.ref,
        container="app",
        previous=True,
        error="The log of this run is no longer on the node",
    )


def crash_bundle() -> EvidenceBundle:
    pod = crashing_pod()
    return EvidenceBundle(scope=SCOPE, collected_at=NOW, pods=[pod], logs=[lost_previous(pod)])


def earlier_lines(store: LogStore, pod: str = "payment-7f9c-abcde") -> None:
    before = ns(STARTED) - 30 * SECOND
    labels = loki_labels(pod=pod)
    store.add(before, "starting payment service", **labels)
    store.add(before + SECOND, "connecting with password=hunter2secret to db", **labels)
    store.add(
        before + 2 * SECOND,
        "FATAL: required environment variable DATABASE_URL is not set",
        **labels,
    )
    # After the restart: not part of "before".
    store.add(ns(STARTED) + SECOND, "starting payment service again", **labels)


async def test_a_diagnosis_quotes_a_line_from_before_the_last_restart(
    client: TestClient, loki: LogStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    await asyncio.to_thread(add, client, loki)
    earlier_lines(loki)
    bundle = crash_bundle()

    async def collected(*_: Any, **__: Any) -> EvidenceBundle:
        return bundle

    monkeypatch.setattr(agent_service, "collect_evidence", collected)
    steps: list[Any] = []

    async def progress(event: Any) -> None:
        steps.append((event.step, event.status, event.detail))

    # No AI model: the rules alone find the cause in the earlier lines.
    report = await agent_service.diagnose(None, SCOPE, Settings(), None, progress)  # type: ignore[arg-type]

    [diagnosis] = report.diagnoses
    assert diagnosis.source == "rules"
    assert diagnosis.root_cause == "Environment variable DATABASE_URL is missing"
    [quoted] = [item for item in diagnosis.proof if item.kind == "log"]
    assert quoted.text == "FATAL: required environment variable DATABASE_URL is not set"
    assert quoted.title == "Log of container app (before the last restart, from Loki 'main')"
    assert quoted.previous is True
    assert ("history", "completed", "1 earlier log from Loki 'main'") in steps

    [excerpt] = bundle.logs
    assert excerpt.origin == "Loki 'main'" and excerpt.previous and excerpt.error is None
    # Redacted like live logs, and only what came before the restart.
    assert "hunter2secret" not in "\n".join(excerpt.lines)
    assert "starting payment service again" not in excerpt.lines
    asked = loki.requests[-1].query
    assert int(asked["end"]) == ns(STARTED) and int(asked["limit"]) <= 201


async def test_the_model_sees_the_earlier_lines_only_redacted(
    client: TestClient, loki: LogStore
) -> None:
    await asyncio.to_thread(add, client, loki)
    earlier_lines(loki)
    bundle = crash_bundle()
    outcome = await evidence.add_earlier_logs(bundle)
    assert outcome == evidence.Outcome(1, "Loki 'main'", None)
    sent = bundle.model_dump_json()  # what any prompt is built from
    assert "hunter2secret" not in sent and "DATABASE_URL is not set" in sent


async def test_without_a_source_nothing_changes(client: TestClient) -> None:
    bundle = crash_bundle()
    before = bundle.model_copy(deep=True)
    assert await evidence.add_earlier_logs(bundle) is None
    assert bundle == before


async def test_the_node_is_asked_first_and_the_store_only_for_what_is_gone(
    client: TestClient, loki: LogStore
) -> None:
    await asyncio.to_thread(add, client, loki)
    pod = crashing_pod()
    on_the_node = LogExcerpt(
        ref=f"{pod.ref}/app", pod=pod.ref, container="app", previous=True, lines=["still here"]
    )
    bundle = EvidenceBundle(scope=SCOPE, collected_at=NOW, pods=[pod], logs=[on_the_node])
    assert evidence.wanted(bundle) == []
    assert await evidence.add_earlier_logs(bundle) is None
    assert loki.requests == []

    calm = pod.model_copy(deep=True)
    calm.containers[0].restart_count = 0
    assert evidence.wanted(EvidenceBundle(scope=SCOPE, collected_at=NOW, pods=[calm])) == []


async def test_a_store_that_is_down_does_not_stop_the_diagnosis(
    client: TestClient, loki: LogStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    await asyncio.to_thread(add, client, loki)
    loki.status = 503
    bundle = crash_bundle()

    async def collected(*_: Any, **__: Any) -> EvidenceBundle:
        return bundle

    monkeypatch.setattr(agent_service, "collect_evidence", collected)
    steps: list[Any] = []

    async def progress(event: Any) -> None:
        steps.append((event.step, event.status, event.detail))

    report = await agent_service.diagnose(None, SCOPE, Settings(), None, progress)  # type: ignore[arg-type]
    assert len(report.diagnoses) == 1
    assert ("history", "failed", "Loki answered with an error (503)") in steps
    assert bundle.logs == [lost_previous(crashing_pod())]


async def test_a_job_whose_pods_are_gone_is_explained_from_the_store(
    client: TestClient, elastic: LogStore
) -> None:
    await asyncio.to_thread(add, client, elastic, index="logs-*")
    at = ns(NOW) - 600 * SECOND
    elastic.add(at, "exporting 10 rows", **es_labels(pod="export-28391-x7k2p", container="main"))
    elastic.add(
        at + SECOND,
        "panic: bucket nightly-exports does not exist",
        **es_labels(pod="export-28391-x7k2p", container="main"),
    )
    # A Job with a longer name is someone else's.
    elastic.add(at + 2 * SECOND, "fatal: other", **es_labels(pod="export-28391-retry-abcde"))
    job = JobSnapshot(
        ref="Job/shop/export-28391",
        name="export-28391",
        namespace="shop",
        failed=3,
        failed_reason="BackoffLimitExceeded",
        backoff_limit=2,
    )
    bundle = EvidenceBundle(scope=SCOPE, collected_at=NOW, jobs=[job])
    outcome = await evidence.add_earlier_logs(bundle)
    assert outcome is not None and outcome.read == 1 and outcome.source == "Elasticsearch 'main'"

    [incident] = correlate(run_detectors(bundle))
    root = incident.root
    assert root.resource == "Job/shop/export-28391" and not root.symptom
    assert root.cause == "bucket nightly-exports does not exist"
    [quoted] = [item for item in resolve(root, bundle) if item.kind == "log"]
    assert quoted.text == "panic: bucket nightly-exports does not exist"
    assert quoted.title.endswith("(a pod that is gone, from Elasticsearch 'main')")

    # Without a store the same Job stays what it was: a symptom with no cause.
    plain = EvidenceBundle(scope=SCOPE, collected_at=NOW, jobs=[job])
    [finding] = [f for f in run_detectors(plain) if f.resource == job.ref]
    assert finding.symptom and finding.cause is None
