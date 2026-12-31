"""One log store for several clusters (ADR 0056, amended): a read about one cluster never
brings another cluster's lines, in the log view and in a diagnosis, for sources saved now and
for rows saved before each cluster had its own value."""

import asyncio
from datetime import timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient

from kubeiq.db.models import LogSource
from kubeiq.db.session import get_sessionmaker
from kubeiq.logsources import evidence, queries
from kubeiq.logsources.models import DEFAULT_FIELDS, NEEDS_LABEL
from tests.fake_logstore import LogStore, selector
from tests.test_log_sources import (
    CLUSTER,
    NOW,
    SECOND,
    SOURCES,
    a_query,
    add,
    body,
    crash_bundle,
    es_labels,
    history,
    loki_labels,
    member,
    ns,
    try_out,
)
from tests.test_log_sources import elastic as elastic  # fixtures
from tests.test_log_sources import loki as loki

PROD = "upload:prod/prod"
POD = "payment-7f9c-abcde"  # the pod of ``crash_bundle``


def text(response: Any) -> list[str]:
    assert response.status_code == 200, response.text
    return [line.split(" ", 1)[1] for line in response.json()["lines"]]


def both_clusters(store: LogStore, labels: Any = loki_labels, name: str = "cluster") -> None:
    """The same namespace and pod in two clusters, as one shared store holds them."""
    at = ns(NOW) - 5 * SECOND
    store.add(at, "from staging", **{name: "staging"}, **labels())
    store.add(at, "from prod", **{name: PROD}, **labels())
    store.add(at, "from prod-eu", **{name: "prod-eu"}, **labels())


def old_row(store: LogStore, **more: Any) -> None:
    """A row as it was saved before each cluster had its own value."""

    async def insert() -> None:
        async with get_sessionmaker()() as session:
            session.add(
                LogSource(
                    name="old",
                    kind="loki",
                    url=store.url,
                    auth="none",
                    fields=DEFAULT_FIELDS["loki"].model_dump(),
                    created_by="admin",
                    **more,
                )
            )
            await session.commit()

    asyncio.run(insert())


# ---------- Saving ----------


@pytest.mark.parametrize("clusters", [[], [CLUSTER, PROD]])
def test_a_source_for_several_clusters_is_refused_without_the_cluster_label(
    client: TestClient, loki: LogStore, clusters: list[str]
) -> None:
    refused = client.post(SOURCES, json=body(loki, clusters=clusters))
    assert refused.status_code == 422 and NEEDS_LABEL in refused.text
    tested = client.post(f"{SOURCES}/test", json={"source": body(loki, clusters=clusters)})
    assert tested.status_code == 422 and loki.requests == []

    saved = add(client, loki)  # one cluster
    widened = client.put(f"{SOURCES}/{saved['id']}", json=body(loki, clusters=clusters))
    assert widened.status_code == 422
    assert client.get(SOURCES).json()[0]["clusters"] == [CLUSTER]


def test_each_cluster_gets_a_value_and_its_id_when_none_is_given(
    client: TestClient, loki: LogStore
) -> None:
    saved = add(
        client,
        loki,
        clusters=[PROD, CLUSTER],
        cluster_field="cluster",
        cluster_values={CLUSTER: " staging ", "upload:gone/gone": "x"},
    )
    assert saved["cluster_values"] == {CLUSTER: "staging", PROD: PROD}
    assert saved["problem"] is None and "cluster_value" not in saved

    same = body(
        loki, name="b", clusters=[CLUSTER, PROD], cluster_field="cluster", cluster_values={}
    )
    same["cluster_values"] = {CLUSTER: "one", PROD: "one"}
    assert "same value" in client.post(SOURCES, json=same).text
    # One value for several clusters, as the form sent it before.
    old_form = body(loki, name="c", clusters=[], cluster_field="cluster", cluster_value="prod")
    assert client.post(SOURCES, json=old_form).status_code == 422


# ---------- Reading ----------


def test_one_store_for_two_clusters_never_gives_the_other_clusters_lines(
    client: TestClient, loki: LogStore
) -> None:
    add(client, loki, clusters=[], cluster_field="cluster", cluster_values={CLUSTER: "staging"})
    both_clusters(loki)
    vera = member(client)  # logs on staging/shop only

    assert text(history(vera)) == ["from staging"]
    assert selector(loki.requests[-1].query["query"])[-1] == ("cluster", "=", "staging")
    assert history(vera, cluster_id=PROD).status_code == 403
    # A cluster with no value of its own is asked for by its ID.
    assert text(history(client, cluster_id=PROD)) == ["from prod"]
    assert selector(loki.requests[-1].query["query"])[-1] == ("cluster", "=", PROD)
    assert text(history(client, cluster_id="upload:other/other")) == []


def test_a_cluster_whose_id_is_another_clusters_value_is_not_answered(
    client: TestClient, loki: LogStore
) -> None:
    add(client, loki, clusters=[], cluster_field="cluster", cluster_values={CLUSTER: "staging"})
    both_clusters(loki)
    assert history(client, cluster_id="staging").status_code == 404
    assert loki.requests == []


def test_documents_of_another_cluster_are_left_out(client: TestClient, elastic: LogStore) -> None:
    add(
        client,
        elastic,
        clusters=[CLUSTER, PROD],
        cluster_field="kubernetes.cluster_name",
        cluster_values={CLUSTER: "staging"},
    )
    both_clusters(elastic, es_labels, "kubernetes.cluster_name")
    assert text(history(client)) == ["from staging"]
    assert text(history(client, cluster_id=PROD)) == ["from prod"]
    assert history(client, cluster_id="upload:other/other").status_code == 404


async def test_a_diagnosis_reads_earlier_lines_of_its_own_cluster_only(
    client: TestClient, loki: LogStore
) -> None:
    await asyncio.to_thread(
        lambda: add(
            client,
            loki,
            clusters=[],
            cluster_field="cluster",
            cluster_values={CLUSTER: "staging"},
        )
    )
    at = ns(NOW - timedelta(minutes=2)) - 30 * SECOND
    loki.add(at, "FATAL: staging lost its database", cluster="staging", **loki_labels(pod=POD))
    loki.add(at, "FATAL: prod card numbers", cluster=PROD, **loki_labels(pod=POD))
    bundle = crash_bundle()
    outcome = await evidence.add_earlier_logs(bundle)
    assert outcome is not None and outcome.read == 1
    sent = bundle.model_dump_json()
    assert "staging lost its database" in sent and "prod card numbers" not in sent


# ---------- Rows saved before ----------


@pytest.mark.parametrize(
    ("row", "why"),
    [
        ({"clusters": []}, "no label that tells them apart"),
        ({"clusters": [CLUSTER, PROD]}, "no label that tells them apart"),
        (
            {"clusters": [], "cluster_field": "cluster", "cluster_value": "staging"},
            "one value of the cluster's label for several clusters",
        ),
        (
            {"clusters": [CLUSTER, PROD], "cluster_field": "cluster", "cluster_value": "prod"},
            "one value of the cluster's label for several clusters",
        ),
    ],
)
def test_an_old_row_for_several_clusters_stops_answering_and_says_why(
    client: TestClient, loki: LogStore, row: dict[str, Any], why: str
) -> None:
    old_row(loki, **row)
    both_clusters(loki)
    vera = member(client)
    for cluster in (CLUSTER, PROD):
        assert history(client, cluster_id=cluster).status_code == 404
    assert history(vera).status_code == 404
    covered = vera.get("/api/v1/logs/coverage", params={"cluster_id": CLUSTER}).json()
    assert covered == {"covered": False, "name": None, "kind": None}
    assert asyncio.run(evidence.add_earlier_logs(crash_bundle())) is None
    assert loki.requests == []

    [listed] = client.get(SOURCES).json()
    assert why in listed["problem"]
    tested = client.post(f"{SOURCES}/{listed['id']}/test").json()
    assert tested["ok"] is False and why in tested["message"]
    assert loki.requests == []

    # Giving the label and the values makes it answer again.
    fixed = body(loki, name="old", clusters=[], cluster_field="cluster")
    fixed["cluster_values"] = {CLUSTER: "staging"}
    assert client.put(f"{SOURCES}/{listed['id']}", json=fixed).json()["problem"] is None
    assert text(history(client)) == ["from staging"]


def test_an_old_row_for_one_cluster_keeps_working(client: TestClient, loki: LogStore) -> None:
    old_row(loki, clusters=[CLUSTER], cluster_field="cluster", cluster_value="staging")
    both_clusters(loki)
    [listed] = client.get(SOURCES).json()
    assert listed["problem"] is None and listed["cluster_values"] == {CLUSTER: "staging"}
    assert text(history(client)) == ["from staging"]
    assert history(client, cluster_id=PROD).status_code == 404


# ---------- The queries ----------


def shape(kind: str, value: str | None, field: str = "cluster") -> queries.Source:
    return queries.Source(
        kind=kind, fields=DEFAULT_FIELDS[kind], index="logs-*", cluster_field=field,
        cluster_value=value,
    )  # fmt: skip


@pytest.mark.parametrize("value", [None, "", "pr\nod"])
def test_a_source_with_a_cluster_label_is_never_asked_without_its_value(value: str | None) -> None:
    with pytest.raises(ValueError, match="no value for the cluster's label"):
        queries.loki_selector(shape("loki", value), a_query())
    with pytest.raises(ValueError, match="no value for the cluster's label"):
        queries.search_body(shape("elasticsearch", value), a_query())


def test_the_cluster_is_part_of_a_document_query_and_checked_in_the_answer() -> None:
    source = shape("elasticsearch", 'prod" OR *', "kubernetes.cluster_name")
    written = queries.search_body(source, a_query())
    assert written["query"]["bool"]["filter"][-1]["bool"]["should"] == [
        {"term": {"kubernetes.cluster_name": 'prod" OR *'}},
        {"term": {"kubernetes.cluster_name.keyword": 'prod" OR *'}},
    ]
    assert "kubernetes.cluster_name" in written["_source"]

    def hit(cluster: Any) -> dict[str, Any]:
        names = {"namespace_name": "shop", "pod_name": "web-1", "container_name": "app"}
        kubernetes = names | ({} if cluster is None else {"cluster_name": cluster})
        return {
            "_source": {
                "@timestamp": "2026-12-31T10:00:00Z",
                "message": str(cluster),
                "kubernetes": kubernetes,
            }
        }

    # A store that matched loosely (analysed text), or ignored the filter altogether.
    answer = {"hits": {"hits": [hit("prod"), hit("prod-eu"), hit(None), hit(["prod", "x"])]}}
    source = shape("elasticsearch", "prod", "kubernetes.cluster_name")
    lines = queries.search_lines(queries.json.dumps(answer).encode(), source, a_query())
    assert [line.text for line in lines] == ["prod"]


def test_a_loki_stream_of_another_cluster_is_dropped() -> None:
    def stream(cluster: str | None) -> dict[str, Any]:
        labels = loki_labels() | ({} if cluster is None else {"cluster": cluster})
        return {"stream": labels, "values": [[str(ns(NOW)), str(cluster)]]}

    answer = {
        "data": {"resultType": "streams", "result": [stream("prod"), stream("dev"), stream(None)]}
    }
    found = queries.loki_streams(
        queries.json.dumps(answer).encode(), shape("loki", "prod"), a_query()
    )
    assert [[line.text for line in lines] for lines in found] == [["prod"]]


def test_a_loki_stream_of_another_namespace_or_pod_is_dropped() -> None:
    def stream(text: str, **labels: str) -> dict[str, Any]:
        return {"stream": loki_labels(**labels), "values": [[str(ns(NOW)), text]]}

    result = [
        stream("ours"),
        stream("other namespace", namespace="kube-system"),
        stream("other pod", pod="db-0"),
        stream("other container", container="sidecar"),
        {"stream": {"pod": "web-1", "container": "app"}, "values": [[str(ns(NOW)), "unnamed"]]},
        {"stream": "web-1", "values": [[str(ns(NOW)), "no labels"]]},
        stream("same start", pod="web-10"),
    ]
    body = queries.json.dumps({"data": {"resultType": "streams", "result": result}}).encode()

    def read(**more: Any) -> list[str]:
        found = queries.loki_streams(body, shape("loki", None, ""), a_query(**more))
        return [line.text for lines in found for line in lines]

    assert read() == ["ours"]
    assert read(prefix=True) == ["ours", "same start"]
    assert read(container=None) == ["ours", "other container"]


# ---------- Test ----------


def test_the_test_button_says_when_a_store_holds_several_clusters(
    client: TestClient, loki: LogStore
) -> None:
    both_clusters(loki)
    alone = try_out(client, loki)  # one named cluster, no label
    assert alone["ok"] is True
    assert (
        "holds logs of several clusters (label cluster: prod-eu, staging, upload"
        in alone["warning"]
    )
    assert "Set the cluster's label to cluster" in alone["warning"]

    wrong = try_out(client, loki, cluster_field="cluster", cluster_values={CLUSTER: "stagin"})
    assert (
        wrong["ok"] is True
        and "No logs of the last 24 hours have cluster = stagin" in wrong["warning"]
    )
    right = try_out(client, loki, cluster_field="cluster", cluster_values={CLUSTER: "staging"})
    assert right["ok"] is True and right["warning"] is None

    gone = try_out(client, loki, cluster_field="region", cluster_values={CLUSTER: "eu"})
    assert gone["ok"] is False and "no label region" in gone["message"]


@pytest.mark.parametrize("keyword_only", [False, True])
def test_the_test_button_says_so_for_documents_too(
    client: TestClient, elastic: LogStore, keyword_only: bool
) -> None:
    elastic.keyword_only = keyword_only
    both_clusters(elastic, es_labels, "kubernetes.cluster_name")
    alone = try_out(client, elastic)
    assert alone["ok"] is True
    assert "several clusters (field kubernetes.cluster_name:" in alone["warning"]
    label = {"cluster_field": "kubernetes.cluster_name"}
    wrong = try_out(client, elastic, **label, cluster_values={CLUSTER: "nope"})
    assert "kubernetes.cluster_name = nope" in wrong["warning"]
    right = try_out(client, elastic, **label, cluster_values={CLUSTER: "staging"})
    assert right["ok"] is True and right["warning"] is None


def test_a_store_of_one_cluster_gets_no_warning(client: TestClient, loki: LogStore) -> None:
    loki.add(ns(NOW), "hello", cluster="staging", **loki_labels())
    assert try_out(client, loki)["warning"] is None
