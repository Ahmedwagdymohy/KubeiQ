"""GitOps awareness (ADR 0050): Argo CD and Flux read from their objects, never from Helm values;
who manages an object; which delivery a change was."""

import asyncio
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient

from kubeiq.changes.models import Change
from kubeiq.core import k8s
from kubeiq.gitops import correlate, reading, service
from kubeiq.gitops.models import App
from tests.fake_api import FakeApi
from tests.test_impact import CLUSTER, viewer  # noqa: F401 - a viewer of shop only

T0 = datetime(2027, 4, 2, 10, 0, tzinfo=UTC)
GOOD, BAD = "a" * 40, "b" * 40
VALUE = "s3cr3t-helm-value"


def stamp(at: datetime) -> str:
    return at.strftime("%Y-%m-%dT%H:%M:%SZ")


def application(name: str = "shop-web", **status: Any) -> dict[str, Any]:
    return {
        "metadata": {"name": name, "namespace": "argocd"},
        "spec": {
            "source": {
                "repoURL": "https://deploy:hunter2@github.com/acme/deploy.git",
                "path": "apps/shop",
                "targetRevision": "main",
                "helm": {"valueFiles": ["values-prod.yaml"], "values": f"password: {VALUE}"},
            },
            "destination": {"namespace": "shop"},
        },
        "status": {
            "sync": {"status": "OutOfSync", "revision": BAD},
            "health": {"status": "Degraded", "message": "Deployment web is failing"},
            "operationState": {"phase": "Succeeded", "finishedAt": stamp(T0)},
            "resources": [
                {"group": "apps", "kind": "Deployment", "namespace": "shop", "name": "web"}
                | {"status": "OutOfSync", "health": {"status": "Degraded"}},
                {"kind": "ConfigMap", "namespace": "shop", "name": "web-config"}
                | {"status": "Synced"},
                {"kind": "Service", "namespace": "bank", "name": "ledger", "status": "Synced"},
            ],
            "history": [
                {"revision": GOOD, "deployedAt": stamp(T0 - timedelta(hours=5))},
                {
                    "revision": BAD,
                    "deployStartedAt": stamp(T0 - timedelta(seconds=20)),
                    "deployedAt": stamp(T0),
                },
            ],
            **status,
        },
    }


def flux_kustomization(**status: Any) -> dict[str, Any]:
    return {
        "metadata": {"name": "shop", "namespace": "flux-system"},
        "spec": {
            "path": "./clusters/prod",
            "sourceRef": {"kind": "GitRepository", "name": "fleet"},
        },
        "status": {
            "conditions": [
                {"type": "Ready", "status": "True", "reason": "ReconciliationSucceeded"}
            ],
            "lastAppliedRevision": f"main@sha1:{GOOD}",
            "inventory": {
                "entries": [
                    {"id": "shop_api_apps_Deployment", "v": "v1"},
                    {"id": "_shop__Namespace", "v": "v1"},
                ]
            },
            **status,
        },
    }


SOURCE = {
    "metadata": {"name": "fleet", "namespace": "flux-system"},
    "spec": {"url": "ssh://git@github.com/acme/fleet", "ref": {"branch": "main"}},
}
RELEASE = {
    "metadata": {"name": "cache", "namespace": "shop"},
    "spec": {
        "chart": {
            "spec": {
                "chart": "redis",
                "version": "19.x",
                "sourceRef": {"kind": "HelmRepository", "name": "bitnami"},
            }
        },
        "values": {"auth": {"password": VALUE}},
    },
    "status": {
        "conditions": [
            {
                "type": "Ready",
                "status": "False",
                "reason": "UpgradeFailed",
                "message": "timed out waiting for the condition",
            }
        ],
        "history": [
            {
                "chartVersion": "19.5.0",
                "status": "deployed",
                "firstDeployed": stamp(T0 - timedelta(days=9)),
                "lastDeployed": stamp(T0 - timedelta(days=2)),
            }
        ],
        "lastAttemptedRevision": "19.6.0",
    },
}


@pytest.fixture
def cluster(monkeypatch: pytest.MonkeyPatch) -> FakeApi:
    api = FakeApi()
    monkeypatch.setattr(reading, "get_json", api.get_json)
    service.forget()
    return api


def test_an_application_is_read_without_its_values_or_credentials(cluster: FakeApi) -> None:
    cluster.serve(reading.ARGO_APPS, [application()])
    state = reading.read(None)  # type: ignore[arg-type]
    assert state.tools == ["argocd"] and not state.forbidden
    app = state.apps[0]
    assert (app.sync, app.health) == ("out_of_sync", "degraded")
    assert app.source.repo == "https://github.com/acme/deploy.git"
    assert app.source.values_files == ["values-prod.yaml"]
    assert app.revision == BAD and app.synced_at == T0
    assert [r.ref for r in app.drifted] == ["Deployment/shop/web"]
    assert [d.revision for d in app.history] == [BAD, GOOD]
    assert VALUE not in state.model_dump_json() and "hunter2" not in state.model_dump_json()


def test_a_failed_sync_says_what_was_tried(cluster: FakeApi) -> None:
    failed = application(
        operationState={
            "phase": "Failed",
            "message": "one or more objects failed to apply",
            "syncResult": {"revision": BAD},
        },
        sync={"status": "OutOfSync", "revision": GOOD},
    )
    cluster.serve(reading.ARGO_APPS, [failed])
    app = reading.read(None).apps[0]  # type: ignore[arg-type]
    assert (app.sync, app.wanted) == ("failed", BAD)
    assert app.message == "one or more objects failed to apply"


def test_flux_apps_with_their_sources_and_what_they_made(cluster: FakeApi) -> None:
    cluster.serve(reading.FLUX_KUSTOMIZATIONS, [flux_kustomization()])
    cluster.serve(reading.FLUX_HELM_RELEASES[1], [RELEASE])  # an older Flux: only v2beta2
    cluster.serve(reading.FLUX_SOURCES["GitRepository"], [SOURCE])
    cluster.serve(
        "/apis/apps/v1/statefulsets",
        [
            {
                "metadata": {
                    "name": "cache-redis",
                    "namespace": "shop",
                    "labels": {
                        "helm.toolkit.fluxcd.io/name": "cache",
                        "helm.toolkit.fluxcd.io/namespace": "shop",
                    },
                }
            }
        ],
    )
    state = reading.read(None)  # type: ignore[arg-type]
    assert state.tools == ["flux"]
    by_kind = {a.kind: a for a in state.apps}
    kustomization, release = by_kind["Kustomization"], by_kind["HelmRelease"]
    assert (kustomization.sync, kustomization.health) == ("synced", "healthy")
    assert kustomization.source.repo == "ssh://github.com/acme/fleet"
    assert kustomization.source.target == "main" and kustomization.source.path == "./clusters/prod"
    assert reading.commit_of(kustomization.revision) == GOOD
    assert [r.ref for r in kustomization.resources] == ["Deployment/shop/api", "Namespace/shop"]
    assert (release.sync, release.health) == ("failed", "degraded")
    assert release.revision == "19.5.0" and release.wanted == "19.6.0"
    assert [r.ref for r in release.resources] == ["StatefulSet/shop/cache-redis"]
    assert VALUE not in state.model_dump_json()


def test_a_cluster_without_the_tools_and_one_that_may_not_read_them(cluster: FakeApi) -> None:
    assert reading.read(None) == reading.State()  # type: ignore[arg-type]
    cluster.refuse(reading.ARGO_APPS)
    cluster.serve(reading.FLUX_KUSTOMIZATIONS, [flux_kustomization(conditions=[])])
    state = reading.read(None)  # type: ignore[arg-type]
    assert state.forbidden == ["argocd"] and state.tools == ["flux"]
    assert state.apps[0].sync == "unknown"


def test_who_manages_an_object(cluster: FakeApi) -> None:
    cluster.serve(reading.ARGO_APPS, [application(), application("other", resources=[])])
    cluster.serve(reading.FLUX_KUSTOMIZATIONS, [flux_kustomization()])
    state = reading.read(None)  # type: ignore[arg-type]
    listed = service.owner_in(state, "Deployment", "shop", "web")
    assert listed and (listed.name, listed.drifted, listed.revision) == ("shop-web", True, BAD)
    assert service.owner_in(state, "ConfigMap", "shop", "web-config").drifted is False  # type: ignore[union-attr]
    assert service.owner_in(state, "Deployment", "shop", "unknown") is None
    # The tool's own mark on the object, for objects no app lists.
    tracked = {"argocd.argoproj.io/tracking-id": "other:apps/Deployment:shop/batch"}
    assert service.owner_in(state, "Deployment", "shop", "batch", {}, tracked).name == "other"  # type: ignore[union-attr]
    flux = {
        "kustomize.toolkit.fluxcd.io/name": "shop",
        "kustomize.toolkit.fluxcd.io/namespace": "flux-system",
    }
    named = service.owner_in(state, "Job", "shop", "migrate", flux)
    # The app lists what it applied and this is not in it: the label is shown, not believed.
    assert named and named.kind == "Kustomization" and named.trusted and not named.verified
    assert listed.trusted and listed.verified
    assert service.delivering(state, "Job", "shop", "migrate", flux) is None
    # A label that names an app that does not exist proves nothing.
    forged = {"helm.toolkit.fluxcd.io/name": "x", "helm.toolkit.fluxcd.io/namespace": "y"}
    assert service.owner_in(state, "Job", "shop", "migrate", forged) is None


def test_the_state_is_read_once_for_everyone_who_asks(cluster: FakeApi) -> None:
    cluster.serve(reading.ARGO_APPS, [application()])

    async def twice() -> None:
        first, second = await asyncio.gather(
            service.state_of("c1", None),  # type: ignore[arg-type]
            service.state_of("c1", None),  # type: ignore[arg-type]
        )
        assert first is second
        assert await service.state_of("c1", None, fresh=True) is not first  # type: ignore[arg-type]

    asyncio.run(twice())
    assert cluster.calls.count(reading.ARGO_APPS) == 2


def change(at: datetime, via: str | None = "Argo CD", kind: str = "rollout", **kw: Any) -> Change:
    return Change(
        kind=kind,  # type: ignore[arg-type]
        ref=kw.pop("ref", "Deployment/shop/web"),
        namespace="shop",
        at=at,
        title="The image went from 1.4.2 to 1.5.0",
        via=via,
        **kw,
    )


def app() -> App:
    found = reading.argo_app(application())
    assert found
    return found


def test_a_change_made_during_a_sync_names_its_commit() -> None:
    during = change(T0 - timedelta(seconds=8), headline="Broke 2 minutes after the image changed")
    earlier = change(T0 - timedelta(hours=5, seconds=30))
    correlate.attach(app(), [during, earlier])
    assert during.source and during.source.exact and during.source.commit == BAD
    assert during.source.repo == "https://github.com/acme/deploy.git"
    assert during.headline == (
        "Broke 2 minutes after the image changed, synced by Argo CD from commit bbbbbbb"
    )
    # No start is known for the older sync: anything in the ten minutes before its end is its.
    assert earlier.source and earlier.source.commit == GOOD and not earlier.outside_git


def test_a_change_made_by_hand_to_an_object_from_git_is_called_that() -> None:
    by_hand = change(T0 + timedelta(minutes=30), via="kubectl")
    scaled = change(T0 + timedelta(minutes=31), via="kubectl", kind="scale")
    correlate.attach(app(), [by_hand, scaled])
    assert by_hand.outside_git and by_hand.source is None
    assert not scaled.outside_git  # an autoscaler or a person: replicas are often left out of Git


def test_without_history_only_the_latest_change_gets_the_current_revision() -> None:
    quiet = app()
    quiet.history = []
    old, new = change(T0 - timedelta(days=1), via="Argo CD"), change(T0, via="Argo CD")
    unknown_writer = change(T0, via=None, ref="ConfigMap/shop/web-config", kind="config")
    correlate.attach(quiet, [old, new, unknown_writer])
    assert old.source is None and unknown_writer.source is None
    assert new.source and not new.source.exact and new.source.revision == BAD


# --- The API: within the caller's access --------------------------------------------------------


@pytest.fixture
def served(monkeypatch: pytest.MonkeyPatch, cluster: FakeApi) -> FakeApi:
    monkeypatch.setattr(k8s, "get_json", cluster.get_json)
    cluster.serve(reading.ARGO_APPS, [application(), application("bank-only", resources=[])])
    return cluster


def test_a_viewer_sees_apps_through_their_namespaces_only(
    viewer: TestClient,  # noqa: F811
    served: FakeApi,
) -> None:
    url = "/api/v1/gitops/apps"
    answer = viewer.get(url, params={"cluster_id": CLUSTER})
    assert answer.status_code == 200
    apps = answer.json()["apps"]
    # Both deliver to shop, so both are listed, without what they hold elsewhere.
    assert [a["name"] for a in apps] == ["bank-only", "shop-web"]
    shop = apps[1]
    assert {r["namespace"] for r in shop["resources"]} == {"shop"} and shop["resources_cut"]
    assert "ledger" not in answer.text
    assert viewer.get(url, params={"cluster_id": CLUSTER, "namespace": "bank"}).status_code == 403
    assert viewer.get(url, params={"cluster_id": "upload:other/other"}).status_code == 403

    owner = "/api/v1/gitops/owner"
    where = {"cluster_id": CLUSTER, "kind": "Deployment", "name": "web"}
    assert viewer.get(owner, params=where | {"namespace": "shop"}).json()["name"] == "shop-web"
    assert viewer.get(owner, params=where | {"namespace": "bank"}).status_code == 403
    assert viewer.get(owner, params=where).status_code == 403


def test_an_admin_sees_everything_and_can_filter(viewer: TestClient, served: FakeApi) -> None:  # noqa: F811
    admin = TestClient(viewer.app, headers={"Authorization": "Bearer " + _key()})
    everything = admin.get("/api/v1/gitops/apps", params={"cluster_id": CLUSTER}).json()
    assert everything["tools"] == ["argocd"]
    assert len(everything["apps"][1]["resources"]) == 3
    bank = admin.get("/api/v1/gitops/apps", params={"cluster_id": CLUSTER, "namespace": "bank"})
    assert [a["name"] for a in bank.json()["apps"]] == ["shop-web"]
    missing = admin.get("/api/v1/gitops/apps", params={"cluster_id": "upload:no/no"})
    assert missing.status_code == 404


def _key() -> str:
    from tests.conftest import MASTER_KEY

    return MASTER_KEY
