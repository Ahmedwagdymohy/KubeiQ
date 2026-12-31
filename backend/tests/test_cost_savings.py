"""Cluster Cost: waste detectors and right-sizing recommendations (ADR 0062)."""

import asyncio
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient

from kubeiq.db.models import WatchIncident
from kubeiq.db.session import get_sessionmaker
from kubeiq.products.cost import rightsize, usage, waste
from kubeiq.products.cost.allocate import Priced, price
from kubeiq.products.cost.prices import PriceSheet
from kubeiq.products.cost.rightsize import Recommendation, Signals
from kubeiq.products.cost.usage import ContainerUsage, Series
from tests.fake_cost import TABLE, Cluster, balancer, claim, container, node, pod, read, shop
from tests.fake_cost import cost_cluster as cost_cluster
from tests.fake_cost import usage as measured
from tests.test_api_tokens import CLUSTER, member, sign_in

NOW = datetime(2026, 12, 31, 12, tzinfo=UTC)
MI = 2**20
GI = 2**30
NONE = Signals(oom={}, scaled={})


def priced(cluster: Cluster) -> Priced:
    return price(read(cluster), TABLE, PriceSheet())


def seen(
    hours: int = 200, cpu: float = 0.1, memory: float = 200 * MI, peak: float | None = None
) -> ContainerUsage:
    return ContainerUsage(
        hours=hours,
        samples=hours * 12,
        first=NOW - timedelta(hours=hours),
        last=NOW,
        cpu_p95=cpu,
        cpu_peak=peak or cpu,
        cpu_mean=cpu / 2,
        memory_peak=memory,
        memory_mean=memory * 0.8,
    )


def one(
    containers: list[dict[str, Any]],
    used: dict[str, ContainerUsage] | None = None,
    now: dict[str, tuple[str, str]] | None = None,
    signals: Signals = NONE,
    owner: tuple[str, str] = ("StatefulSet", "db"),
    **more: Any,
) -> list[Recommendation]:
    cluster = Cluster().put("nodes", node("node-a"))
    cluster.put("pods", pod("db-0", owner=owner, containers=containers, **more))
    cluster.measured(measured("db-0", **(now or {"app": ("50m", "100Mi")})))
    history: dict[Series, ContainerUsage] = {
        ("shop", owner[0], owner[1], name): value for name, value in (used or {}).items()
    }
    return rightsize.recommend(priced(cluster), history, "KubeiQ's own measurements", signals, NOW)


# --- Right-sizing ------------------------------------------------------------------------------


def test_rounding_goes_up_to_a_step_people_would_type() -> None:
    assert rightsize.round_cpu(0.0123) == 0.015
    assert rightsize.round_cpu(0.123) == 0.13
    assert rightsize.round_cpu(1.23) == 1.3
    assert rightsize.round_cpu(0.1) == 0.1
    assert rightsize.round_memory(100 * MI) == 112 * MI
    assert rightsize.round_memory(1.01 * GI) == 1088 * MI
    assert rightsize.round_memory(64 * MI) == 64 * MI


def test_an_over_requested_container_gets_its_measured_need() -> None:
    (rec,) = one([container(cpu="2", memory="4Gi")], {"app": seen(cpu=0.31, memory=900 * MI)})
    assert rec.cpu.recommended == 0.31 and rec.cpu.p95 == 0.31
    # Never below the highest use seen plus the margin.
    assert rec.memory.recommended == rightsize.round_memory(900 * MI * 1.15)
    assert rec.memory.recommended >= 900 * MI * 1.15
    assert rec.direction == "lower" and rec.confidence == "high" and rec.applicable
    assert rec.hours == 200 and rec.source == "KubeiQ's own measurements"
    assert rec.monthly > 0 and not rec.notes and not rec.needs_restart


def test_the_saving_is_what_the_pods_are_charged_less() -> None:
    cluster = Cluster().put("nodes", node("node-a"))
    cluster.put(
        "pods",
        pod("web-1", containers=[container(cpu="2", memory="1Gi")]),
        pod("web-2", containers=[container(cpu="2", memory="1Gi")]),
    )
    cluster.measured(
        measured("web-1", app=("100m", "700Mi")), measured("web-2", app=("100m", "700Mi"))
    )
    found = priced(cluster)
    history = {("shop", "ReplicaSet", "web-5d9", "app"): seen(cpu=0.5, memory=800 * MI)}
    (rec,) = rightsize.recommend(found, history, "x", NONE, NOW)
    rate = found.nodes[0].rates.cpu_core_hour
    assert rec.pods == 2 and rec.memory.recommended is None  # 1Gi against 920Mi: not worth it
    assert rec.monthly == pytest.approx(2 * 1.5 * rate * 730)


def test_small_changes_are_no_recommendation() -> None:
    assert (
        one([container(cpu="120m", memory="256Mi")], {"app": seen(cpu=0.1, memory=200 * MI)}) == []
    )
    # A big share of a tiny amount is still tiny.
    tiny = one(
        [container(cpu="30m", memory="64Mi")],
        {"app": seen(cpu=0.01, memory=40 * MI)},
        now={"app": ("5m", "30Mi")},
    )
    assert tiny == []


def test_a_container_that_was_never_measured_gets_none() -> None:
    cluster = Cluster(metrics=False).put("nodes", node("node-a")).put("pods", pod("a"))
    assert rightsize.recommend(priced(cluster), {}, "x", NONE, NOW) == []


def test_a_first_look_says_that_it_is_one() -> None:
    (rec,) = one([container(cpu="2", memory="4Gi")], now={"app": ("100m", "500Mi")})
    assert rec.confidence == "low" and rec.hours == 0 and rec.source == "metrics-server, now"
    assert [n.kind for n in rec.notes] == ["first_look"]
    assert rec.cpu.recommended == 0.1 and rec.memory.recommended == 576 * MI
    (short,) = one([container(cpu="2", memory="4Gi")], {"app": seen(hours=5)})
    assert short.confidence == "low" and [n.kind for n in short.notes] == ["short_history"]
    (day,) = one([container(cpu="2", memory="4Gi")], {"app": seen(hours=30)})
    assert day.confidence == "medium" and not day.notes


def test_an_oom_kill_raises_memory_and_never_lowers_it() -> None:
    killed = [
        {
            "name": "app",
            "restartCount": 4,
            "lastState": {
                "terminated": {"reason": "OOMKilled", "finishedAt": "2026-12-29T12:00:00Z"}
            },
        }
    ]
    (rec,) = one(
        [container(cpu="100m", memory="512Mi", limits={"memory": "512Mi"})],
        {"app": seen(cpu=0.1, memory=300 * MI)},
        statuses=killed,
    )
    assert rec.memory.recommended == 640 * MI and rec.memory.recommended_limit == 640 * MI
    assert rec.direction == "raise" and rec.monthly < 0
    (note,) = rec.notes
    assert note.kind == "oom" and "2 days ago" in note.text


def test_the_rules_remember_an_oom_kill_the_pod_no_longer_shows() -> None:
    signals = Signals(oom={"shop/StatefulSet/db": NOW - timedelta(days=6)}, scaled={})
    (rec,) = one(
        [container(cpu="100m", memory="1Gi", limits={"memory": "1Gi"})],
        {"app": seen(cpu=0.1, memory=300 * MI)},
        signals=signals,
    )
    assert rec.memory.recommended == 1280 * MI and "6 days ago" in rec.notes[0].text
    old = Signals(oom={"shop/StatefulSet/db": NOW - timedelta(days=20)}, scaled={})
    (lowered,) = one(
        [container(cpu="100m", memory="1Gi", limits={"memory": "1Gi"})],
        {"app": seen(cpu=0.1, memory=300 * MI)},
        signals=old,
    )
    assert lowered.memory.recommended == 352 * MI and lowered.direction == "lower"


def test_cpu_at_its_limit_is_raised() -> None:
    (rec,) = one(
        [container(cpu="200m", memory="256Mi", limits={"cpu": "200m"})],
        {"app": seen(cpu=0.2, memory=200 * MI)},
    )
    assert rec.cpu.recommended == 0.25 and rec.cpu.recommended_limit == 0.25
    assert [n.kind for n in rec.notes] == ["at_limit"] and rec.direction == "raise"


def test_a_limit_below_the_new_request_moves_with_it() -> None:
    (rec,) = one(
        [container(cpu="100m", memory="128Mi", limits={"memory": "256Mi"})],
        {"app": seen(cpu=0.1, memory=400 * MI)},
    )
    assert rec.memory.recommended == 464 * MI and rec.memory.recommended_limit == 464 * MI


def test_jvm_and_python_memory_needs_a_restart() -> None:
    java = container(cpu="100m", memory="4Gi", image="eclipse-temurin:21-jre")
    (rec,) = one([java], {"app": seen(memory=1 * GI)})
    assert rec.needs_restart and [n.kind for n in rec.notes] == ["jvm"]
    worker = container(
        cpu="100m", memory="4Gi", image="acme/api:1", command=["gunicorn", "app:api"]
    )
    (py,) = one([worker], {"app": seen(memory=1 * GI)})
    assert py.needs_restart and [n.kind for n in py.notes] == ["python"]
    # Only CPU changes: the runtime does not matter.
    cpu_only = container(cpu="2", memory="256Mi", image="openjdk:21")
    (cpu,) = one([cpu_only], {"app": seen(cpu=0.2, memory=200 * MI)})
    assert not cpu.needs_restart and not cpu.notes


def test_an_autoscaler_on_the_same_resource_is_flagged() -> None:
    cluster = shop()
    cluster.put(
        "horizontalpodautoscalers",
        {
            "metadata": {"name": "web", "namespace": "shop"},
            "spec": {
                "scaleTargetRef": {"kind": "Deployment", "name": "web"},
                "metrics": [{"type": "Resource", "resource": {"name": "cpu"}}],
            },
        },
    )
    found = priced(cluster)
    scaled = rightsize.autoscaled(found)
    assert scaled == {"shop/Deployment/web": {"cpu"}}
    history = {("shop", "Deployment", "web", "app"): seen(cpu=0.12, memory=900 * MI)}
    recs = rightsize.recommend(found, history, "x", Signals(oom={}, scaled=scaled), NOW)
    (rec,) = [r for r in recs if r.name == "web"]
    assert rec.cpu.recommended == 0.12 and rec.memory.recommended is None
    assert [n.kind for n in rec.notes] == ["autoscaler"] and "on cpu" in rec.notes[0].text


def test_a_container_without_requests_is_told_so() -> None:
    (rec,) = one([container(cpu=None, memory=None)], {"app": seen(cpu=0.2, memory=300 * MI)})
    assert rec.cpu.request is None and rec.cpu.recommended == 0.2
    assert "no_request" in [n.kind for n in rec.notes]
    assert rec.monthly < 0  # it was charged by its use; a request reserves more than that


def test_a_bare_pod_is_recommended_but_not_applied() -> None:
    cluster = Cluster().put("nodes", node("node-a"))
    cluster.put("pods", pod("solo", owner=None, containers=[container(cpu="2", memory="2Gi")]))
    cluster.measured(measured("solo", app=("10m", "100Mi")))
    (rec,) = rightsize.recommend(priced(cluster), {}, "x", NONE, NOW)
    assert rec.kind == "Pod" and not rec.applicable


# --- Waste -------------------------------------------------------------------------------------


def findings(
    cluster: Cluster, history: dict[Series, ContainerUsage] | None = None, **kw: Any
) -> dict[str, waste.Finding]:
    found = priced(cluster)
    recs = rightsize.recommend(found, history or {}, "x", NONE, NOW)
    return {f.id: f for f in waste.detect(found, history or {}, recs, now=NOW, **kw)}


def test_a_healthy_busy_cluster_has_no_waste() -> None:
    cluster = Cluster().put("nodes", node("node-a"))
    cluster.put("pods", pod("web-1", containers=[container(cpu="500m", memory="512Mi")]))
    cluster.measured(measured("web-1", app=("400m", "400Mi")))
    assert findings(cluster) == {}


def test_an_idle_workload() -> None:
    cluster = Cluster().put("nodes", node("node-a"))
    cluster.put(
        "pods",
        pod("old-1", owner=("StatefulSet", "old")),
        pod("busy", owner=("StatefulSet", "busy")),
    )
    cluster.measured(measured("old-1", app=("1m", "20Mi")), measured("busy", app=("400m", "900Mi")))
    quiet = {("shop", "StatefulSet", "old", "app"): seen(hours=100, cpu=0.002, memory=20 * MI)}
    found = findings(cluster, quiet)
    idle = found["idle_workload:shop/StatefulSet/old"]
    assert idle.confidence == "medium" and idle.monthly > 0
    # What shows whether it is right comes first; what stops it is marked as such.
    assert idle.check == "kubectl -n shop describe statefulset old"
    assert idle.command == "kubectl -n shop scale statefulset old --replicas=0"
    assert idle.destructive
    assert "100 measured hours" in idle.evidence[1] and "not network traffic" in idle.evidence[2]
    assert "over_requested:shop/StatefulSet/old" not in found  # one finding per workload
    # One quiet measurement proves nothing: without a history nothing is called idle.
    assert "idle_workload:shop/StatefulSet/old" not in findings(cluster)
    # A short history is a low confidence, and says how short.
    short = {("shop", "StatefulSet", "old", "app"): seen(hours=3, cpu=0.002)}
    first = findings(cluster, short)["idle_workload:shop/StatefulSet/old"]
    assert first.confidence == "low" and "3 measured hours" in first.evidence[1]
    # It was busy this week: not idle, whatever it does now.
    busy = {("shop", "StatefulSet", "old", "app"): seen(hours=100, cpu=0.3)}
    assert "idle_workload:shop/StatefulSet/old" not in findings(cluster, busy)


def test_a_young_or_system_workload_is_left_alone() -> None:
    cluster = Cluster().put("nodes", node("node-a"))
    cluster.put(
        "pods",
        pod("new-1", owner=("StatefulSet", "new"), created="2026-12-31T10:00:00Z"),
        pod("dns-1", "kube-system", owner=("StatefulSet", "dns")),
    )
    cluster.measured(
        measured("new-1", app=("1m", "20Mi")), measured("dns-1", "kube-system", app=("1m", "20Mi"))
    )
    assert not [k for k in findings(cluster) if k.startswith("idle")]


def test_a_namespace_where_everything_is_idle_is_one_finding() -> None:
    cluster = Cluster().put("nodes", node("node-a"))
    cluster.put(
        "pods",
        pod("a-0", "demo", owner=("StatefulSet", "a")),
        pod("b-0", "demo", owner=("StatefulSet", "b")),
        pod("c-0", owner=("StatefulSet", "c")),
    )
    cluster.measured(
        *(
            measured(n, ns, app=("1m", "20Mi"))
            for n, ns in (("a-0", "demo"), ("b-0", "demo"), ("c-0", "shop"))
        )
    )
    quiet = {
        (ns, "StatefulSet", name, "app"): seen(hours=100, cpu=0.002)
        for ns, name in (("demo", "a"), ("demo", "b"), ("shop", "c"))
    }
    found = findings(cluster, quiet)
    assert set(found) == {"abandoned_namespace:demo", "idle_workload:shop/StatefulSet/c"}
    gone = found["abandoned_namespace:demo"]
    assert gone.kind == "Namespace" and gone.monthly == pytest.approx(
        2 * found["idle_workload:shop/StatefulSet/c"].monthly
    )


def test_over_requested_comes_from_right_sizing() -> None:
    cluster = Cluster().put("nodes", node("node-a"))
    cluster.put(
        "pods",
        pod("api-0", owner=("StatefulSet", "api"), containers=[container(cpu="3", memory="8Gi")]),
    )
    cluster.measured(measured("api-0", app=("300m", "1Gi")))
    history = {("shop", "StatefulSet", "api", "app"): seen(cpu=0.4, memory=1 * GI)}
    found = findings(cluster, history)
    (only,) = found.values()
    assert only.type == "over_requested" and only.confidence == "high"
    assert only.evidence[0] == "app requests 3 cores of CPU and peaks at 400m"
    assert only.evidence[1] == "app requests 8Gi of memory and peaks at 1Gi"
    recs = rightsize.recommend(priced(cluster), history, "x", NONE, NOW)
    assert only.monthly == pytest.approx(recs[0].monthly)


def test_a_workload_that_never_became_ready() -> None:
    cluster = Cluster().put("nodes", node("node-a"))
    broken = pod(
        "bad-1",
        owner=("StatefulSet", "bad"),
        statuses=[{"name": "app", "restartCount": 211}],
        ready=False,
    )
    cluster.put("pods", broken)
    cluster.measured(measured("bad-1", app=("1m", "10Mi")))
    (only,) = findings(cluster).values()
    assert only.type == "never_ready" and only.confidence == "high"
    assert (
        only.evidence[0] == "0 of 1 pods are ready" and "211 container restarts" in only.evidence[2]
    )


def stored(cluster: Cluster) -> Cluster:
    cluster.put(
        "persistentvolumeclaims",
        claim("data-db-0"),
        claim("data-old-0"),
        claim("scratch", size="10Gi"),
        claim("reports"),
        claim("uploads"),
    )
    cluster.put(
        "statefulsets",
        {
            "metadata": {"name": "old", "namespace": "shop"},
            "spec": {"replicas": 0, "volumeClaimTemplates": [{"metadata": {"name": "data"}}]},
        },
    )
    mounts = {"spec": {"volumes": [{"persistentVolumeClaim": {"claimName": "uploads"}}]}}
    cluster.put(
        "deployments",
        {
            "metadata": {"name": "api", "namespace": "shop"},
            "spec": {"replicas": 0, "template": mounts},
        },
    )
    nightly = {"spec": {"volumes": [{"persistentVolumeClaim": {"claimName": "reports"}}]}}
    cluster.put(
        "cronjobs",
        {
            "metadata": {"name": "nightly", "namespace": "shop"},
            "spec": {"jobTemplate": {"spec": {"template": nightly}}},
        },
    )
    return cluster


def test_storage_nobody_uses() -> None:
    cluster = stored(shop())
    cluster.put(
        "persistentvolumes",
        {
            "metadata": {"name": "lost", "creationTimestamp": "2026-06-01T00:00:00Z"},
            "spec": {"capacity": {"storage": "200Gi"}, "persistentVolumeReclaimPolicy": "Retain"},
            "status": {"phase": "Released"},
        },
    )
    found = findings(cluster)
    lost = found["unattached_volume:/PersistentVolume/lost"]
    # A Released volume still holds what its claim wrote: not "high".
    assert lost.monthly == pytest.approx(8) and lost.confidence == "medium"
    assert lost.check == "kubectl describe persistentvolume lost" and lost.destructive
    assert lost.command == "kubectl delete persistentvolume lost" and "cloud console" in lost.action
    scratch = found["unused_claim:shop/PersistentVolumeClaim/scratch"]
    assert scratch.confidence == "low" and scratch.destructive
    assert scratch.check == "kubectl -n shop describe pvc scratch"
    assert scratch.command == "kubectl -n shop delete pvc scratch"
    assert "does not know when a pod last mounted it" in scratch.evidence[1]
    assert "unused_claim:shop/PersistentVolumeClaim/data-db-0" not in found  # db-0 mounts it


def test_a_claim_something_would_mount_again_is_never_offered_for_deletion() -> None:
    """A workload at zero, a StatefulSet's own claims, a CronJob between two runs: each needs
    its claim the moment it runs again. The finding says whose it is and has no delete command."""
    found = findings(stored(shop()))
    for name, owner in (
        ("data-old-0", "StatefulSet old"),
        ("uploads", "Deployment api"),
        ("reports", "CronJob nightly"),
    ):
        one = found[f"unused_claim:shop/PersistentVolumeClaim/{name}"]
        assert one.command is None and not one.destructive and one.confidence == "low", name
        assert owner in one.evidence[2] and owner in one.action
        assert "Do not delete the claim" in one.action
        assert one.check == f"kubectl -n shop describe pvc {name}"


def test_what_a_sleeping_workload_needs_is_not_waste() -> None:
    cluster = stored(shop())
    cluster.put("services", balancer("api"))
    cluster.answers["/api/v1/services"][0]["spec"]["selector"] = {"app": "api"}
    cluster.answers["/api/v1/services"][0]["metadata"]["creationTimestamp"] = "2026-11-01T00:00:00Z"
    api = cluster.answers["/apis/apps/v1/deployments"][0]
    api["spec"]["template"]["metadata"] = {"labels": {"app": "api"}}
    awake = findings(cluster)
    assert "unused_claim:shop/PersistentVolumeClaim/uploads" in awake
    front = awake["idle_load_balancer:shop/Service/api"]
    # It fronts a workload at zero: said, with no delete command.
    assert front.command is None and front.confidence == "low" and "Deployment api" in front.action
    # KubeiQ holds that workload asleep: its claim and its load balancer wait for it.
    held = findings(cluster, sleeping=lambda _ns, kind, name: (kind, name) == ("Deployment", "api"))
    assert "unused_claim:shop/PersistentVolumeClaim/uploads" not in held
    assert "idle_load_balancer:shop/Service/api" not in held
    assert "unused_claim:shop/PersistentVolumeClaim/scratch" in held
    # A namespace with a sleep schedule: nothing in it that is at rest is called waste.
    scheduled = findings(cluster, sleeping_namespaces=frozenset({"shop"}))
    assert not [
        f for f in scheduled.values() if f.namespace == "shop" and f.type != "over_requested"
    ]


def test_a_load_balancer_with_nothing_behind_it() -> None:
    cluster = shop()
    lb = {
        "metadata": {
            "name": "web",
            "namespace": "shop",
            "creationTimestamp": "2026-11-01T00:00:00Z",
        },
        "spec": {"type": "LoadBalancer", "selector": {"app": "web"}},
    }
    cluster.put("services", lb)
    assert "idle_load_balancer:shop/Service/web" in findings(cluster)
    cluster.put(
        "endpointslices",
        {
            "metadata": {"namespace": "shop", "labels": {"kubernetes.io/service-name": "web"}},
            "endpoints": [{"addresses": ["10.0.0.1"], "conditions": {"ready": True}}],
        },
    )
    assert "idle_load_balancer:shop/Service/web" not in findings(cluster)
    # Without the right to read endpoints nothing is claimed.
    cluster.put("endpointslices")
    cluster.refuse("/apis/discovery.k8s.io/v1/endpointslices")
    assert "idle_load_balancer:shop/Service/web" not in findings(cluster)


def test_no_delete_command_when_kubeiq_cannot_know_who_needs_it() -> None:
    """A delete command is offered only when KubeiQ read everything that could use the thing and
    found nothing. Owned by another object (an operator's database), or a kind KubeiQ could
    not read: the finding stays, the command does not."""
    scratch = "unused_claim:shop/PersistentVolumeClaim/scratch"
    assert findings(stored(shop()))[scratch].command  # nothing uses or owns it

    owned = stored(shop())
    claims = owned.answers["/api/v1/persistentvolumeclaims"]
    next(c for c in claims if c["metadata"]["name"] == "scratch")["metadata"]["ownerReferences"] = [
        {"kind": "Cluster", "name": "pg", "apiVersion": "postgresql.cnpg.io/v1"}
    ]
    one = findings(owned)[scratch]
    assert one.command is None and not one.destructive
    assert any("owns it" in line for line in one.evidence) and "Do not delete" in one.action

    blind = stored(shop())
    blind.put("cronjobs")
    blind.refuse("/apis/batch/v1/cronjobs")
    one = findings(blind)[scratch]
    assert one.command is None and not one.destructive
    assert any("could not read cronjobs" in line for line in one.evidence)


def test_a_load_balancer_is_not_offered_for_deletion_when_something_is_meant_to_answer() -> None:
    def lb(**meta: Any) -> dict[str, Any]:
        return {
            "metadata": {
                "name": "front",
                "namespace": "shop",
                "creationTimestamp": "2026-11-01T00:00:00Z",
                **meta,
            },
            "spec": {"type": "LoadBalancer", "selector": {"app": "front"}},
        }

    front = "idle_load_balancer:shop/Service/front"
    alone = findings(shop().put("services", lb()))[front]
    assert alone.command == "kubectl -n shop delete service front" and alone.confidence == "medium"

    # Pods its selector picks, none of them ready (crash-looping, or an operator's pods that
    # no template KubeiQ read makes): something is meant to answer.
    cluster = shop().put("services", lb())
    cluster.answers["/api/v1/pods"].append(
        pod("front-0", owner=("Cluster", "front"), labels={"app": "front"}, ready=False)
    )
    picked = findings(cluster)[front]
    assert picked.command is None and picked.confidence == "low"
    assert any("picks 1 pods" in line for line in picked.evidence)

    owner = [{"kind": "Gateway", "name": "edge"}]
    owned = findings(shop().put("services", lb(ownerReferences=owner)))[front]
    assert owned.command is None and any("owns it" in line for line in owned.evidence)

    blind = shop().put("services", lb())
    blind.put("daemonsets")
    blind.refuse("/apis/apps/v1/daemonsets")
    unknown = findings(blind)[front]
    assert unknown.command is None and any("daemonsets" in line for line in unknown.evidence)


def parked(cluster: Cluster) -> Cluster:
    cluster.put(
        "deployments",
        {
            "metadata": {
                "name": "parked",
                "namespace": "shop",
                "creationTimestamp": "2026-10-01T00:00:00Z",
            },
            "spec": {"replicas": 0},
        },
    )
    return cluster


def test_an_empty_node() -> None:
    cluster = shop()
    cluster.put("nodes", node("node-a"), node("node-b"), node("node-c"))
    empty = findings(cluster)["empty_node:/Node/node-c"]
    assert empty.monthly == pytest.approx(0.214 * 730) and empty.namespace is None


def test_a_workload_at_zero_is_dated_by_what_kubeiq_saw() -> None:
    """The cluster does not record when a workload went to zero. Without measurements of its
    own KubeiQ says nothing; with them it says "at least", and never offers to delete."""
    key = "zero_replicas:shop/Deployment/parked"
    cluster = parked(shop())
    assert key not in findings(cluster)  # nothing measured: nothing known
    # KubeiQ has watched the cluster for 200 hours and never saw a pod of it.
    others = {("shop", "Deployment", "web", "app"): seen(hours=200)}
    never = findings(cluster, others)[key]
    assert never.title == "parked has been at zero for at least 8 days"
    assert never.command is None and not never.destructive and never.confidence == "low"
    assert never.check == "kubectl -n shop describe deployment parked"
    assert "never saw a pod of it" in never.evidence[1]
    # Its pods were measured three days ago: at zero for three days at most, so not a finding.
    recent = seen(hours=100)
    recent = ContainerUsage(**{**recent.__dict__, "last": NOW - timedelta(days=3)})
    assert key not in findings(cluster, {**others, ("shop", "Deployment", "parked", "app"): recent})
    # Measured ten days ago for the last time.
    long_ago = ContainerUsage(**{**recent.__dict__, "last": NOW - timedelta(days=10)})
    last = findings(cluster, {**others, ("shop", "Deployment", "parked", "app"): long_ago})[key]
    assert "last measured a pod of it 10 days ago" in last.evidence[1]
    # A week of measuring is the least: three days of it say nothing about a week.
    assert key not in findings(cluster, {("shop", "Deployment", "web", "app"): seen(hours=72)})


def test_a_workload_an_autoscaler_or_a_schedule_holds_at_zero_is_not_waste() -> None:
    key = "zero_replicas:shop/Deployment/parked"
    others = {("shop", "Deployment", "web", "app"): seen(hours=200)}
    cluster = parked(shop())
    asleep = waste.detect(priced(cluster), others, [], sleeping=lambda *_: True, now=NOW)
    assert not [f for f in asleep if f.type == "zero_replicas"]
    assert key not in findings(cluster, others, sleeping_namespaces=frozenset({"shop"}))
    # KEDA makes a HorizontalPodAutoscaler for every ScaledObject, also at zero.
    cluster.put(
        "horizontalpodautoscalers",
        {
            "metadata": {"name": "keda-hpa-parked", "namespace": "shop"},
            "spec": {"scaleTargetRef": {"kind": "Deployment", "name": "parked"}},
        },
    )
    assert key not in findings(cluster, others)


def test_kubeiq_and_its_agent_are_never_called_waste() -> None:
    cluster = Cluster().put("nodes", node("node-a"))
    cluster.put(
        "pods",
        pod("agent-1", "kubeiq-agent", owner=("StatefulSet", "kubeiq-agent")),
        pod("checks-1", "kubeiq-node-checks", owner=("StatefulSet", "checks")),
        pod(
            "elsewhere-1",
            "tools",
            owner=("StatefulSet", "elsewhere"),
            labels={"app.kubernetes.io/name": "kubeiq-agent"},
        ),
        pod("old-1", owner=("StatefulSet", "old")),
    )
    cluster.measured(
        *(
            measured(name, ns, app=("1m", "20Mi"))
            for name, ns in (
                ("agent-1", "kubeiq-agent"),
                ("checks-1", "kubeiq-node-checks"),
                ("elsewhere-1", "tools"),
                ("old-1", "shop"),
            )
        )
    )
    quiet = {
        (ns, "StatefulSet", name, "app"): seen(hours=100, cpu=0.002)
        for ns, name in (
            ("kubeiq-agent", "kubeiq-agent"),
            ("kubeiq-node-checks", "checks"),
            ("tools", "elsewhere"),
            ("shop", "old"),
        )
    }
    assert set(findings(cluster, quiet)) == {"idle_workload:shop/StatefulSet/old"}


# --- The API -----------------------------------------------------------------------------------


def test_savings_over_the_api(client: TestClient, cost_cluster: Cluster) -> None:
    member(client, "dev", ["lab"])
    cost_cluster.put(
        "pods",
        *cost_cluster.answers["/api/v1/pods"],
        pod(
            "big",
            "lab",
            owner=("StatefulSet", "big"),
            containers=[container(cpu="3", memory="512Mi")],
        ),
    )
    cost_cluster.measured(
        *cost_cluster.answers["/apis/metrics.k8s.io/v1beta1/pods"],
        measured("big", "lab", app=("200m", "400Mi")),
    )
    body = client.get("/api/v1/cost/savings", params={"cluster_id": CLUSTER}).json()
    assert body["whole"] and body["monthly"] > 0 and body["measured_hours"] == 0
    assert any("Right-Sizing lists them" in note for note in body["notes"])
    kinds = {f["type"] for f in body["findings"]}
    assert "over_requested" in kinds
    assert body["possible_monthly"] == pytest.approx(sum(f["monthly"] for f in body["findings"]))
    assert body["possible_monthly"] == pytest.approx(sum(body["by_type"].values()))

    sizing = client.get("/api/v1/cost/rightsizing", params={"cluster_id": CLUSTER}).json()
    assert sizing["whole"] and sizing["metrics"] and sizing["lower_monthly"] > 0
    assert {"lab/StatefulSet/big/app"} <= {r["id"] for r in sizing["recommendations"]}
    mine = sign_in(client, "dev", "dev-password").get(
        "/api/v1/cost/rightsizing", params={"cluster_id": CLUSTER}
    )
    assert {r["namespace"] for r in mine.json()["recommendations"]} == {"lab"}
    assert client.get("/api/v1/cost/rightsizing", params={"cluster_id": "nope"}).status_code == 404

    dev = (
        sign_in(client, "dev", "dev-password")
        .get("/api/v1/cost/savings", params={"cluster_id": CLUSTER})
        .json()
    )
    assert not dev["whole"] and dev["idle_monthly"] is None
    assert {f["namespace"] for f in dev["findings"]} == {"lab"}


def test_the_rules_of_watch_reach_right_sizing(client: TestClient, cost_cluster: Cluster) -> None:
    member(client, "dev", [])
    from kubeiq.clusters.registry import get_registry
    from kubeiq.products.cost import service

    async def run() -> list[Recommendation]:
        async with get_sessionmaker()() as session:
            session.add(
                WatchIncident(
                    cluster_id=CLUSTER,
                    namespace="shop",
                    workload="StatefulSet/shop/db",
                    type="OOMKilled",
                    severity="critical",
                    title="db: OOMKilled",
                    root_cause="Out of memory",
                    last_seen=datetime.now(UTC) - timedelta(days=3),
                )
            )
            await session.commit()
            for hour in range(30):
                at = datetime.now(UTC) - timedelta(hours=hour + 1)
                await usage.record(
                    session,
                    CLUSTER,
                    (await service.see(session, get_registry(), CLUSTER)).priced,
                    at,
                )
            service.forget_cache()
            _, sized = await service.size(session, get_registry(), CLUSTER)
            assert sized.hours == 30
            return sized.recommendations

    recs = {r.id: r for r in asyncio.run(run())}
    db = recs["shop/StatefulSet/db/postgres"]
    assert db.confidence == "medium" and db.hours == 30
    assert any(n.kind == "oom" and "3 days ago" in n.text for n in db.notes)
    assert db.memory.recommended == 5 * GI  # 4Gi and a quarter, never less
