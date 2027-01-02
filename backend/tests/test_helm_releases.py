"""Helm releases in Cluster Manager: metadata only, honest about what is unknown (ADR 0034)."""

import json
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient
from kubernetes.client.exceptions import ApiException
from loguru import logger

from kubeiq.agent.tools import AgentTools
from kubeiq.clusters.kube import METADATA_LIST, METADATA_ONLY
from kubeiq.clusters.registry import ClusterRegistry
from kubeiq.collectors.models import Scope
from kubeiq.products.manager import edit, helm, resources
from kubeiq.products.manager.helm import reading, service
from kubeiq.products.manager.models import Kind
from kubeiq.products.map import collector as map_collector
from tests.test_impact import CLUSTER, viewer  # noqa: F401 - a viewer of shop only

VALUE = "c3VwZXItc2VjcmV0LXZhbHVl"  # in every payload below; it must never come out anywhere
LONG_AGO = datetime.now(UTC) - timedelta(days=3)
OLD = str(int((LONG_AGO - timedelta(days=30)).timestamp()))


def record(
    name: str,
    revision: int,
    status: str,
    namespace: str = "shop",
    at: datetime = LONG_AGO,
    **labels: str,
) -> dict[str, Any]:
    stamp = at.strftime("%Y-%m-%dT%H:%M:%SZ")
    return {
        "metadata": {
            "name": f"sh.helm.release.v1.{name}.v{revision}",
            "namespace": namespace,
            "creationTimestamp": stamp,
            "labels": {
                "owner": "helm",
                "name": name,
                "status": status,
                "version": str(revision),
                "modifiedAt": OLD,
                **labels,
            },
            "annotations": {"kubectl.kubernetes.io/last-applied-configuration": VALUE},
            "managedFields": [{"manager": "Helm", "time": stamp}],
        },
        "data": {"release": VALUE},
    }


def owned(
    name: str,
    release: str,
    namespace: str = "shop",
    home: str = "shop",
    chart: str | None = "web-1.2.3",
) -> dict[str, Any]:
    return {
        "metadata": {
            "name": name,
            "namespace": namespace,
            "labels": {"app.kubernetes.io/managed-by": "Helm"}
            | ({"helm.sh/chart": chart} if chart else {}),
            "annotations": {
                "meta.helm.sh/release-name": release,
                "meta.helm.sh/release-namespace": home,
            },
        },
        "data": {"password": VALUE},
        "spec": {"env": VALUE},
    }


class FakeApi:
    """An API server that honours selectors, pages and the Accept header, as a real one does."""

    def __init__(self) -> None:
        self.objects: dict[str, list[dict[str, Any]]] = {}
        self.fails: dict[str, int] = {}  # "secrets", or "shop/secrets" for one namespace
        self.calls: list[tuple[str, str]] = []  # path, Accept
        self.page: int | None = None
        self.expire = False

    def request(
        self,
        _api: Any,
        method: str,
        path: str,
        *,
        query: list[tuple[str, Any]] | None = None,
        accept: str = "application/json",
        **_: Any,
    ) -> dict[str, Any]:
        assert method == "GET"
        self.calls.append((path, accept))
        parts = path.split("/")
        namespace = parts[parts.index("namespaces") + 1] if "namespaces" in parts else None
        after = parts[parts.index("namespaces") + 2 :] if namespace else parts[-1:]
        resource = after[0]
        for key in (resource, f"{namespace}/{resource}"):
            if key in self.fails:
                raise ApiException(status=self.fails[key], reason="no")
        items = [
            o
            for o in self.objects.get(resource, [])
            if namespace is None or o["metadata"].get("namespace") == namespace
        ]
        if len(after) > 1:
            found = next((o for o in items if o["metadata"]["name"] == after[1]), None)
            if not found:
                raise ApiException(status=404)
            return self._shown(found, accept)
        params = dict(query or [])
        for term in filter(None, str(params.get("labelSelector", "")).split(",")):
            key, _, value = term.partition("=")
            items = [o for o in items if (o["metadata"].get("labels") or {}).get(key) == value]
        items.sort(key=lambda o: (o["metadata"].get("namespace") or "", o["metadata"]["name"]))
        start = int(params.get("continue", 0))
        if start and self.expire:
            raise ApiException(status=410, reason="Gone")
        limit = min(int(params.get("limit", 10**6)), self.page or 10**6)
        rest = {"continue": str(start + limit)} if start + limit < len(items) else {}
        return {
            "metadata": rest,
            "items": [self._shown(o, accept) for o in items[start : start + limit]],
        }

    @staticmethod
    def _shown(obj: dict[str, Any], accept: str) -> dict[str, Any]:
        whole = "as=PartialObjectMetadata" not in accept
        return json.loads(json.dumps(obj if whole else {"metadata": obj["metadata"]}))  # type: ignore[no-any-return]


@pytest.fixture
def cluster(monkeypatch: pytest.MonkeyPatch) -> FakeApi:
    fake = FakeApi()
    fake.objects = {
        "secrets": [
            record("web", 9, "superseded"),
            record("web", 10, "deployed"),
            record("web", 2, "superseded"),
            record("vault", 1, "deployed", "bank"),
        ],
        "deployments": [
            owned("web", "web"),
            owned("vault", "vault", "bank", "bank", "vault-0.9.0"),
        ],
    }
    for module in (reading, resources, map_collector):
        monkeypatch.setattr(module, "request", fake.request)
    monkeypatch.setattr(ClusterRegistry, "api_client", lambda *_: None)
    return fake


@pytest.fixture
def logged() -> Iterator[list[str]]:
    lines: list[str] = []
    sink = logger.add(lines.append, level="TRACE", backtrace=True, diagnose=True)  # type: ignore[arg-type]
    yield lines
    logger.remove(sink)


def listed(namespaces: list[str] | None = None) -> helm.ReleaseList:
    return helm.releases(None, namespaces)  # type: ignore[arg-type]


def one(name: str = "web", namespaces: list[str] | None = None) -> helm.ReleaseDetail:
    found = helm.release(None, "shop", name, namespaces)  # type: ignore[arg-type]
    assert found
    return found


def test_releases_from_the_labels_of_their_records(cluster: FakeApi) -> None:
    vault, web = listed().releases
    assert (vault.namespace, vault.name, vault.revision) == ("bank", "vault", 1)
    # Ten comes after nine, although "v10" sorts before "v9".
    assert (web.status, web.revision, web.revisions, web.storage) == ("deployed", 10, 3, "secrets")
    assert [(c.name, c.version) for c in web.charts] == [("web", "1.2.3")]
    assert web.advice is None
    # Helm copies modifiedAt from the revision before, so the label alone would say a month ago.
    assert web.changed and datetime.fromisoformat(web.changed) == LONG_AGO.replace(microsecond=0)


def test_one_release_with_its_history_objects_and_commands(cluster: FakeApi) -> None:
    cluster.objects["services"] = [owned("web", "web"), owned("other", "other")]
    cluster.objects["configmaps"] = [owned("web-dashboards", "web", "monitoring")]
    cluster.objects["clusterroles"] = [owned("web-reader", "web")]
    del cluster.objects["clusterroles"][0]["metadata"]["namespace"]
    web = one()
    assert [(r.revision, r.rollback) for r in web.history] == [
        (10, None),
        (9, "helm rollback web 9 -n shop"),
        (2, "helm rollback web 2 -n shop"),
    ]
    assert [(o.kind, o.namespace, o.name) for o in web.objects] == [
        ("Deployment", "shop", "web"),
        ("Service", "shop", "web"),
        ("ConfigMap", "monitoring", "web-dashboards"),
        ("ClusterRole", None, "web-reader"),
    ]
    assert [c.command for c in web.commands] == [
        "helm history web -n shop",
        "helm get values web -n shop",
        "helm rollback web 9 -n shop",
    ]
    assert not web.limited and web.unchecked == [] and web.cut == []
    assert helm.release(None, "shop", "nope", None) is None  # type: ignore[arg-type]


def test_every_request_is_for_metadata_and_no_value_comes_out(
    client: TestClient,
    viewer: TestClient,  # noqa: F811 - puts the cluster in a project
    cluster: FakeApi,
    logged: list[str],
) -> None:
    """The rule this feature stands on: Secrets, and Helm's records in ConfigMaps, are asked for as
    metadata with no fallback to the whole object."""
    cluster.objects["configmaps"] = [record("cm", 1, "deployed"), owned("web", "web")]
    cluster.objects["secrets"].append(owned("web-login", "web"))
    where = {"cluster_id": CLUSTER, "namespace": "shop"}
    answers = [
        client.get("/api/v1/manager/helm/releases", params={"cluster_id": CLUSTER}),
        client.get("/api/v1/manager/helm/releases", params=where),
        client.get("/api/v1/manager/helm/release", params=where | {"name": "web"}),
        client.get("/api/v1/manager/helm/release", params=where | {"name": "cm"}),
    ]
    assert [a.status_code for a in answers] == [200] * 4
    assert "web-login" in answers[2].text and '"storage":"configmaps"' in answers[3].text
    assert {accept for _, accept in cluster.calls} == {reading.METADATA}
    assert "application/json" not in reading.METADATA.split(";")[1:]
    assert "," not in reading.METADATA

    # The same records opened as objects, and read by the map.
    for resource, name in (("configmaps", "cm"), ("secrets", "web")):
        full = f"sh.helm.release.v1.{name}.v{1 if name == 'cm' else 10}"
        opened = client.get(
            "/api/v1/manager/object",
            params=where | {"version": "v1", "resource": resource, "name": full},
        )
        assert opened.json()["values_hidden"] is True
        assert cluster.calls[-1][1] == METADATA_ONLY
        answers.append(opened)
    names, gaps = map_collector._configmaps(None, Scope(cluster_id="x"))  # type: ignore[arg-type]
    assert "shop/web" in names and gaps == []
    assert cluster.calls[-1][1] == METADATA_LIST

    assert not [a.url for a in answers if VALUE in a.text]
    assert VALUE not in "".join(logged)


def test_a_payload_that_comes_anyway_is_dropped(
    cluster: FakeApi, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An API server, or a proxy before it, that ignores the Accept header."""
    monkeypatch.setattr(cluster, "_shown", lambda obj, _accept: obj)
    assert VALUE not in listed().model_dump_json() + one().model_dump_json()
    name = "sh.helm.release.v1.web.v10"
    assert VALUE not in resources.get_object(None, "", "v1", "secrets", "shop", name).yaml  # type: ignore[arg-type]


def test_a_model_does_not_get_a_record_kept_in_a_configmap() -> None:
    tools = AgentTools.__new__(AgentTools)
    tools.core = SimpleNamespace()  # type: ignore[assignment]  # any read fails the test
    answer = tools.get_configmap("shop", "sh.helm.release.v1.web.v1")
    assert "data" not in answer and "not read" in answer["note"]


def test_records_are_not_written_either() -> None:
    kind = Kind(
        group="",
        version="v1",
        resource="configmaps",
        kind="ConfigMap",
        label="",
        namespaced=True,
        verbs=[],
    )
    obj = {"metadata": {"name": "sh.helm.release.v1.web.v1"}}
    with pytest.raises(edit.EditError, match="with Helm instead"):
        edit.apply(None, kind, obj, "shop", None, True)  # type: ignore[arg-type]


@pytest.mark.parametrize("name", ["web", "sh.helm.release"])
def test_other_configmaps_still_open(cluster: FakeApi, name: str) -> None:
    cluster.objects["configmaps"] = [{"metadata": {"name": name, "namespace": "shop"}, "data": {}}]
    found = resources.get_object(None, "", "v1", "configmaps", "shop", name)  # type: ignore[arg-type]
    assert not found.values_hidden and "data" in found.object


def test_releases_in_configmaps_get_commands_that_find_them(cluster: FakeApi) -> None:
    cluster.objects = {"configmaps": [record("cm", 1, "superseded"), record("cm", 2, "deployed")]}
    cm = one("cm")
    assert cm.storage == "configmaps"
    assert cm.commands[-1].command == "HELM_DRIVER=configmap helm rollback cm 1 -n shop"


def test_a_release_moved_between_storages_is_listed_once(cluster: FakeApi) -> None:
    newer = LONG_AGO + timedelta(days=1)
    cluster.objects["configmaps"] = [record("web", 11, "deployed", at=newer)]
    web = next(r for r in listed().releases if r.name == "web")
    assert (web.storage, web.revision, web.revisions) == ("configmaps", 11, 1)


def test_without_access_to_secrets_the_objects_still_tell(cluster: FakeApi) -> None:
    """What KubeiQ's own read-only role allows: no Secrets at all."""
    cluster.fails["secrets"] = 403
    found = listed()
    assert found.records == "refused"
    web = next(r for r in found.releases if r.name == "web")
    assert web.source == "objects" and web.charts[0].version == "1.2.3"
    assert (web.status, web.revision, web.revisions, web.changed) == (None,) * 4
    detail = one()
    assert detail.records == "refused" and detail.history == []
    assert detail.unchecked == ["Secret"]
    assert detail.commands[-1].command == "helm rollback web <revision> -n shop"

    cluster.fails = {"bank/secrets": 403}
    assert listed(["bank", "shop"]).records == "partly"


def test_objects_without_a_record_do_not_claim_a_status(cluster: FakeApi) -> None:
    cluster.objects["deployments"].append(owned("kept", "gone", chart=None))
    gone = next(r for r in listed().releases if r.name == "gone")
    assert (gone.source, gone.status, gone.charts) == ("objects", None, [])


def test_reads_that_fail_are_said_and_an_unreachable_cluster_is_an_error(
    client: TestClient,
    viewer: TestClient,  # noqa: F811 - puts the cluster in a project
    cluster: FakeApi,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cluster.fails = {"secrets": 500, "jobs": 403, "cronjobs": 404}
    found = listed()
    assert (found.records, found.unchecked) == ("failed", ["Job"])
    cluster.fails = {"configmaps": 401}
    with pytest.raises(ApiException):
        listed()

    def down(*_: Any, **__: Any) -> Any:
        raise OSError("connection refused")

    monkeypatch.setattr(reading, "request", down)
    answer = client.get("/api/v1/manager/helm/releases", params={"cluster_id": CLUSTER})
    assert answer.status_code == 502 and "unreachable" in answer.json()["detail"]


def test_credentials_for_one_namespace_say_so(cluster: FakeApi) -> None:
    original = cluster.request

    def only_shop(api: Any, method: str, path: str, **kw: Any) -> Any:
        if "/namespaces/" not in path:
            raise ApiException(status=403)
        return original(api, method, path, **kw)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(reading, "request", only_shop)
        web = one()
    assert web.objects and "other namespaces" in web.unchecked
    assert "ClusterRole" in web.unchecked and "Deployment" not in web.unchecked


def test_long_lists_are_paged_and_a_cut_is_said(
    cluster: FakeApi, monkeypatch: pytest.MonkeyPatch
) -> None:
    cluster.objects = {
        "secrets": [record(f"r{i}", v, "deployed") for i in range(5) for v in (1, 2, 3)]
    }
    cluster.page = 4
    assert [r.revisions for r in listed().releases] == [3] * 5
    assert listed().cut == []

    monkeypatch.setattr(reading, "MAX_RECORDS", 8)
    cut = listed()
    # r2 was read only in part, so it is left out instead of shown with an old revision.
    assert [r.name for r in cut.releases] == ["r0", "r1"]
    assert "releases are missing" in cut.cut[0]

    monkeypatch.setattr(reading, "MAX_RECORDS", 5000)
    cluster.expire = True  # the list expired between two pages
    assert [r.name for r in listed().releases] == ["r0"] and listed().cut


def test_many_objects_and_revisions_are_capped(
    cluster: FakeApi, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(service, "MAX_SHOWN", 3)
    monkeypatch.setattr(service, "MAX_HISTORY", 2)
    monkeypatch.setattr(reading, "MAX_OBJECTS", 4)
    cluster.page = 2
    cluster.objects["deployments"] = [owned(f"web-{i}", "web") for i in range(9)]
    web = one()
    assert (len(web.history), web.more_revisions, web.revisions) == (2, 1, 3)
    assert (len(web.objects), web.more_objects) == (3, 1)
    assert web.cut and "Deployment" in web.cut[0]
    assert listed().cut and "Deployment" in listed().cut[0]

    monkeypatch.setattr(service, "MAX_NAMESPACES", 1)
    assert "1 of 2 namespaces" in listed(["bank", "shop"]).cut[0]


@pytest.mark.parametrize(
    ("history", "title", "command"),
    [
        (["superseded", "deployed", "failed"], "The Last Change Failed", "helm rollback web 2"),
        (["failed"], "The Install Failed", "helm upgrade --install web <chart>"),
        (["failed", "failed"], "The Last Change Failed", "helm upgrade --install web <chart>"),
        # Tried with Helm 3 and 4: it repeats the interrupted install and clears the lock.
        (["pending-install"], "The Install Is Stuck", "helm rollback web 1"),
        (["deployed", "pending-upgrade"], "The Upgrade Is Stuck", "helm rollback web 1"),
        (["failed", "pending-upgrade"], "The Upgrade Is Stuck", "helm rollback web 2"),
        (
            ["superseded", "failed", "pending-rollback"],
            "The Rollback Is Stuck",
            "helm rollback web 1",
        ),
        (["uninstalling"], "The Uninstall Did Not Finish", "helm uninstall web"),
    ],
)
def test_failed_and_stuck_releases_come_first_with_the_way_out(
    cluster: FakeApi, history: list[str], title: str, command: str
) -> None:
    cluster.objects["secrets"] = [record("aaa", 1, "deployed", "bank")] + [
        record("web", i, status) for i, status in enumerate(history, 1)
    ]
    web = listed().releases[0]
    assert web.name == "web" and web.advice
    assert (web.advice.tone, web.advice.title) == ("critical", title)
    assert web.advice.commands == ["helm history web -n shop", f"{command} -n shop"]


@pytest.mark.parametrize("status", ["pending-install", "pending-upgrade", "uninstalling"])
def test_a_change_that_just_started_is_not_called_stuck(cluster: FakeApi, status: str) -> None:
    # Helm 4 carries modifiedAt over from the last revision; that must not make it look old.
    just_now = datetime.now(UTC) - timedelta(seconds=30)  # at run time: the suite is long
    cluster.objects["secrets"] = [record("web", 1, status, at=just_now)]
    web = one()
    assert web.advice and web.advice.tone == "info" and web.advice.commands == []


@pytest.mark.parametrize("status", ["deployed", "superseded", "uninstalled", "strange"])
def test_other_statuses_need_no_advice(cluster: FakeApi, status: str) -> None:
    cluster.objects["secrets"] = [record("web", 1, status)]
    web = one()
    assert web.advice is None and web.status == ("unknown" if status == "strange" else status)


@pytest.mark.parametrize(
    ("label", "name", "version"),
    [
        ("ingress-nginx-4.11.3", "ingress-nginx", "4.11.3"),
        ("redis-ha-4.1.0-rc.1", "redis-ha", "4.1.0-rc.1"),
        ("app-2-1.0.0_build.5", "app-2", "1.0.0+build.5"),
        ("web-v1.2.0", "web", "v1.2.0"),
        ("web", "web", None),
        ("a" * 55 + "-1.2.345", "a" * 55, None),  # as long as a label may be: likely cut
    ],
)
def test_chart_labels(label: str, name: str, version: str | None) -> None:
    chart = reading.to_chart(label)
    assert (chart.name, chart.version, chart.label) == (name, version, label)


def test_subcharts_are_all_named_and_strange_names_are_ignored(cluster: FakeApi) -> None:
    cluster.objects["deployments"] = [
        owned("web", "web"),
        owned("web-db", "web", chart="postgresql-15.5.0"),
        owned("evil", "web;reboot"),
        owned("evil2", "$(id)", home="shop"),
        owned("evil3", "x", home="../kube-system"),
    ]
    cluster.objects["secrets"].append(record("bad$name", 1, "deployed"))
    [vault, web] = listed().releases
    assert vault.name == "vault"
    assert [c.name for c in web.charts] == ["postgresql", "web"]


def test_a_viewer_sees_only_their_namespaces(viewer: TestClient, cluster: FakeApi) -> None:  # noqa: F811
    cluster.objects["configmaps"] = [
        owned("web-dashboards", "web", "monitoring"),  # shop's release, elsewhere
        owned("vault-hook", "vault", "shop", "bank", "vault-0.9.0"),  # bank's release, in shop
        record("ledger", 1, "deployed", "bank"),
    ]
    cluster.objects["clusterroles"] = [owned("web-reader", "web")]
    url = "/api/v1/manager/helm/releases"
    everything = viewer.get(url, params={"cluster_id": CLUSTER})
    assert everything.status_code == 200
    assert [r["name"] for r in everything.json()["releases"]] == ["web"]
    assert viewer.get(url, params={"cluster_id": CLUSTER, "namespace": "shop"}).json() == (
        everything.json()
    )
    assert viewer.get(url, params={"cluster_id": CLUSTER, "namespace": "bank"}).status_code == 403
    assert viewer.get(url, params={"cluster_id": "upload:other/other"}).status_code == 403

    url = "/api/v1/manager/helm/release"
    mine = viewer.get(url, params={"cluster_id": CLUSTER, "namespace": "shop", "name": "web"})
    assert [o["name"] for o in mine.json()["objects"]] == ["web"] and mine.json()["limited"]
    assert not [word for word in ("bank", "monitoring", "web-reader") if word in mine.text]
    # bank's release has an object in shop. That does not open the release, or say it exists.
    for namespace, status in (("bank", 403), ("shop", 404)):
        where = {"cluster_id": CLUSTER, "namespace": namespace, "name": "vault"}
        assert viewer.get(url, params=where).status_code == status
    assert all("/namespaces/shop/" in path for path, _ in cluster.calls)


@pytest.mark.parametrize("name", ["web,owner!=helm", "..", "Web", "a" * 54, "web%20"])
def test_a_name_cannot_change_the_question(client: TestClient, cluster: FakeApi, name: str) -> None:
    where = {"cluster_id": CLUSTER, "namespace": "shop", "name": name}
    assert client.get("/api/v1/manager/helm/release", params=where).status_code == 404
    assert cluster.calls == []
