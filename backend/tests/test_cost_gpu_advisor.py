"""Cluster Cost: the GPU view and the autoscaler advisor (ADR 0066)."""

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from kubernetes.client.exceptions import ApiException

from kubeiq.products.cost import advisor, gpu, opencost, service
from kubeiq.products.cost.advisor import Extra
from kubeiq.products.cost.allocate import Priced, price
from kubeiq.products.cost.prices import PriceSheet
from tests.fake_cost import TABLE, Cluster, container, node, pod, read
from tests.fake_cost import cost_cluster as cost_cluster
from tests.test_api_tokens import CLUSTER, member, sign_in
from tests.test_cost_opencost import Api

NOW = datetime(2026, 12, 31, 12, tzinfo=UTC)
ONE_GPU = {"nvidia.com/gpu": "1"}


def priced(cluster: Cluster) -> Priced:
    return price(read(cluster), TABLE, PriceSheet())


def gpu_pod(name: str, owner: tuple[str, str], image: str = "trainer:1", **more: Any) -> dict:
    return pod(
        name,
        namespace="ml",
        on=more.pop("on", "gpu-a"),
        owner=owner,
        containers=[container(cpu="1", memory="4Gi", limits=ONE_GPU, image=image)],
        **more,
    )


def ml(cluster: Cluster) -> Cluster:
    """Two GPU nodes of two GPUs each. gpu-a: a trainer and a week-old notebook. gpu-b: nothing.
    A model server waits for a GPU that no node can give."""
    labels = {"nvidia.com/gpu.product": "NVIDIA-A10G"}
    gpus = {"nvidia.com/gpu": "2"}
    cluster.put(
        "nodes",
        node("gpu-a", "g5.xlarge", labels=labels, **gpus),
        node("gpu-b", "g5.xlarge", labels={**labels, "nvidia.com/gpu.replicas": "4"}, **gpus),
        node("node-a"),
    )
    waiting = gpu_pod("llm-0", ("StatefulSet", "llm"), "vllm/vllm-openai:v1", on=None)
    waiting["status"] = {
        "phase": "Pending",
        "conditions": [
            {
                "type": "PodScheduled",
                "status": "False",
                "message": "0/3 nodes are available: 3 Insufficient nvidia.com/gpu.",
            }
        ],
    }
    cluster.put(
        "pods",
        gpu_pod("train-1", ("Job", "train"), created="2026-12-31T06:00:00Z"),
        gpu_pod("nb-0", ("StatefulSet", "nb"), "jupyter/pytorch:1", created="2026-12-20T00:00:00Z"),
        waiting,
        pod(
            "dcgm-x",
            namespace="gpu-operator",
            on="gpu-a",
            owner=("DaemonSet", "dcgm"),
            labels={"app": "nvidia-dcgm-exporter"},
        ),
        pod("web-1", on="node-a"),
    )
    return cluster


DCGM_PAGE = """# HELP DCGM_FI_DEV_GPU_UTIL GPU utilization (in %).
DCGM_FI_DEV_GPU_UTIL{gpu="0",Hostname="gpu-a",namespace="ml",pod="train-1",container="app"} 91
DCGM_FI_DEV_GPU_UTIL{gpu="1",Hostname="gpu-a",namespace="ml",pod="nb-0",container="app"} 0
DCGM_FI_DEV_FB_USED{gpu="0",Hostname="gpu-a",namespace="ml",pod="train-1",container="app"} 20480
DCGM_FI_DEV_FB_USED{gpu="1",Hostname="gpu-a",namespace="ml",pod="nb-0",container="app"} 512
DCGM_FI_DEV_GPU_UTIL{gpu="2",Hostname="gpu-a"} 0
DCGM_FI_DEV_GPU_UTIL{gpu="3",Hostname="gpu-a",namespace="ml",pod="gone",container="app"} NaN
DCGM_FI_DEV_GPU_TEMP{gpu="0",Hostname="gpu-a",namespace="ml",pod="train-1"} 70
"""


def report(
    cluster: Cluster,
    page: str | Exception | None = DCGM_PAGE,
    namespace: str | None = "gpu-operator",
    quiet_for: timedelta = timedelta(hours=2),
) -> gpu.GpuReport:
    """``namespace``: the one an admin confirmed. ``quiet_for``: how long the notebook's every
    reading has been low."""
    found = priced(cluster)

    def fetch(_api: Any, path: str) -> str:
        assert path == "/api/v1/namespaces/gpu-operator/pods/dcgm-x:9400/proxy/metrics"
        if isinstance(page, Exception):
            raise page
        return page or ""

    original = opencost.page
    opencost.page = fetch  # type: ignore[assignment]
    try:
        status, readings = gpu.read_dcgm(None, found, namespace)  # type: ignore[arg-type]
    finally:
        opencost.page = original
    quiet = {("ml", "nb-0"): NOW - quiet_for}
    return gpu.report("c", found, status, readings, (False, []), NOW, quiet)


def test_who_holds_the_gpus_and_what_it_costs() -> None:
    found = report(ml(Cluster()))
    assert (found.gpus, found.requested) == (4, 2)
    a, b = sorted(found.nodes, key=lambda n: n.name)
    assert (a.model, a.sharing, a.requested, a.basis) == ("NVIDIA-A10G", "whole", 2, "list")
    assert (b.sharing, b.requested) == ("time_sliced", 0)
    # The GPU part of the node's list price, and all of gpu-b's is given to nobody.
    assert a.monthly > 0 and a.unallocated_monthly == 0
    assert b.unallocated_monthly == pytest.approx(b.monthly)
    assert found.unallocated_monthly == pytest.approx(found.monthly / 2)

    by_name = {w.name: w for w in found.workloads}
    assert by_name["train"].role == "training" and by_name["nb"].role == "notebook"
    assert by_name["llm"].role == "model_server"
    assert by_name["train"].monthly > 0 and by_name["llm"].monthly == 0  # on no node, no charge


def test_dcgm_says_which_gpu_is_idle() -> None:
    found = report(ml(Cluster()))
    assert found.dcgm.state == "read" and found.dcgm.exporters == 1
    by_name = {w.name: w for w in found.workloads}
    train, notebook = by_name["train"], by_name["nb"]
    assert train.reading and train.reading.percent == 91 and train.reading.memory_gb == 20
    assert train.flags == []
    assert notebook.reading and notebook.reading.percent == 0
    assert notebook.flags == ["idle", "notebook"]
    assert found.idle_monthly == pytest.approx(notebook.monthly)

    # One low reading is a model between two requests. Idle is half an hour of them.
    briefly = report(ml(Cluster()), quiet_for=timedelta(minutes=5))
    assert {w.name: w.flags for w in briefly.workloads}["nb"] == ["notebook"]
    # A pod that started minutes ago is loading its model, not idle.
    cluster = ml(Cluster())
    cluster.answers["/api/v1/pods"][1]["metadata"]["creationTimestamp"] = "2026-12-31T11:40:00Z"
    assert {w.name: w.flags for w in report(cluster).workloads}["nb"] == []


def test_without_dcgm_nothing_is_called_idle() -> None:
    none = report(ml(Cluster()), ApiException(status=503))
    assert none.dcgm.state == "error"
    assert all(w.reading is None and "idle" not in w.flags for w in none.workloads)
    # The notebook is still a week old, which needs no exporter to see.
    assert {w.name: w.flags for w in none.workloads}["nb"] == ["notebook"]

    refused = report(ml(Cluster()), ApiException(status=403))
    assert refused.dcgm.state == "forbidden"
    assert refused.dcgm.grant and "-n gpu-operator" in refused.dcgm.grant
    assert "pods/proxy" in refused.dcgm.grant

    cluster = ml(Cluster())
    cluster.answers["/api/v1/pods"] = [
        p for p in cluster.answers["/api/v1/pods"] if p["metadata"]["name"] != "dcgm-x"
    ]
    assert report(cluster, namespace=None).dcgm.state == "none"


def test_only_the_confirmed_namespaces_exporter_is_read() -> None:
    """A pod with the exporter's label in any namespace could report any GPU as idle, and have
    the API server fetch a page from a pod its author chose. Nothing is read until an admin
    confirms the namespace, and then only pods in it."""
    cluster = ml(Cluster())
    posing = pod(
        "dcgm-fake",
        namespace="anyones",
        on="gpu-a",
        owner=("DaemonSet", "dcgm"),
        labels={"app": "nvidia-dcgm-exporter"},
    )
    cluster.answers["/api/v1/pods"].append(posing)
    found = priced(cluster)
    api = Api(DCGM_PAGE.encode())
    status, readings = gpu.read_dcgm(api, found, None)  # type: ignore[arg-type]
    assert status.state == "found" and readings == {} and api.paths == []
    assert status.suggested == ["gpu-operator", "anyones"] and status.grant is None
    # Confirmed, and read through the real client: the impostor's page is never asked for.
    status, readings = gpu.read_dcgm(api, found, "gpu-operator")  # type: ignore[arg-type]
    assert status.state == "read" and status.exporters == 1 and status.namespace == "gpu-operator"
    assert api.paths == ["/api/v1/namespaces/gpu-operator/pods/dcgm-x:9400/proxy/metrics"]
    assert readings[("ml", "train-1")].percent == 91


def test_one_exporter_that_refuses_does_not_stop_the_others() -> None:
    cluster = ml(Cluster())
    second = pod(
        "dcgm-y",
        namespace="gpu-operator",
        on="gpu-b",
        owner=("DaemonSet", "dcgm"),
        labels={"app": "nvidia-dcgm-exporter"},
    )
    cluster.answers["/api/v1/pods"].append(second)
    found = priced(cluster)
    asked = []

    def fetch(_api: Any, path: str) -> str:
        asked.append(path)
        if "dcgm-x" in path:
            raise ApiException(status=403)
        return DCGM_PAGE

    original = opencost.page
    opencost.page = fetch  # type: ignore[assignment]
    try:
        status, readings = gpu.read_dcgm(None, found, "gpu-operator")  # type: ignore[arg-type]
    finally:
        opencost.page = original
    assert len(asked) == 2 and status.state == "read" and ("ml", "nb-0") in readings


def test_what_waits_for_a_gpu_and_why() -> None:
    found = report(ml(Cluster()))
    assert [(w.name, w.gpus, w.queue) for w in found.waiting] == [("llm-0", 1, None)]
    assert "Insufficient nvidia.com/gpu" in found.waiting[0].reason
    assert {w.name: w.flags for w in found.workloads}["llm"] == ["pending"]


def test_kueue_says_why_a_job_waits() -> None:
    cluster = Cluster()
    template = {"spec": {"containers": [{"resources": {"requests": {"nvidia.com/gpu": "2"}}}]}}

    def workload(name: str, *conditions: dict[str, str], gpus: bool = True) -> dict[str, Any]:
        return {
            "metadata": {
                "name": name,
                "namespace": "ml",
                "creationTimestamp": "2026-12-31T10:00:00Z",
            },
            "spec": {
                "queueName": "research",
                "podSets": [{"count": 2, "template": template if gpus else {"spec": {}}}],
            },
            "status": {"conditions": list(conditions)},
        }

    cluster.serve(
        gpu.KUEUE,
        [
            workload(
                "sweep",
                {
                    "type": "QuotaReserved",
                    "status": "False",
                    "message": "couldn't assign flavors: insufficient quota for nvidia.com/gpu",
                },
            ),
            workload("running", {"type": "Admitted", "status": "True"}),
            workload("cpu-only", gpus=False),
        ],
    )
    from kubeiq.core import k8s

    original = k8s.get_json
    k8s.get_json = cluster.get_json  # type: ignore[assignment]
    try:
        here, waiting = gpu.read_kueue(None)  # type: ignore[arg-type]
        assert here and [(w.name, w.queue, w.gpus) for w in waiting] == [("sweep", "research", 4)]
        assert "insufficient quota" in waiting[0].reason
        cluster.answers.pop(gpu.KUEUE)
        assert gpu.read_kueue(None) == (False, [])  # type: ignore[arg-type]
    finally:
        k8s.get_json = original


def test_the_gpu_page_keeps_to_what_a_reader_may_see(
    client: TestClient, cost_cluster: Cluster
) -> None:
    ml(cost_cluster)
    whole = client.get("/api/v1/cost/gpu", params={"cluster_id": CLUSTER})
    assert whole.status_code == 404  # not registered yet
    member(client, "dev", ["shop"])
    whole = client.get("/api/v1/cost/gpu", params={"cluster_id": CLUSTER}).json()
    assert len(whole["nodes"]) == 2 and len(whole["workloads"]) == 3
    # Found and not read: no admin confirmed its namespace yet.
    assert whole["dcgm"]["state"] == "found" and whole["dcgm"]["suggested"] == ["gpu-operator"]
    saved = client.put(
        "/api/v1/cost/sources", json={"cluster_id": CLUSTER, "dcgm_namespace": "gpu-operator"}
    )
    assert saved.status_code == 200
    whole = client.get("/api/v1/cost/gpu", params={"cluster_id": CLUSTER}).json()
    assert whole["dcgm"]["state"] in ("error", "forbidden")  # the fake cluster has no proxy
    assert whole["dcgm"]["namespace"] == "gpu-operator"

    dev = sign_in(client, "dev", "dev-password")
    mine = dev.get("/api/v1/cost/gpu", params={"cluster_id": CLUSTER}).json()
    assert mine["nodes"] == [] and mine["workloads"] == [] and mine["waiting"] == []
    refused = dev.get("/api/v1/cost/autoscaling", params={"cluster_id": CLUSTER})
    assert refused.status_code == 403


def test_idle_needs_readings_that_stayed_low(
    client: TestClient, cost_cluster: Cluster, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One reading of 0% is a model between two requests. A GPU is idle when every reading of
    half an hour was low, and one busy reading starts the count again."""
    ml(cost_cluster)
    member(client, "dev", [])
    client.put(
        "/api/v1/cost/sources", json={"cluster_id": CLUSTER, "dcgm_namespace": "gpu-operator"}
    )
    page = [DCGM_PAGE]
    monkeypatch.setattr(opencost, "page", lambda *_: page[0])

    def notebook() -> list[str]:
        service._gpus.clear()  # the next look reads the exporter again
        got = client.get("/api/v1/cost/gpu", params={"cluster_id": CLUSTER}).json()
        assert got["dcgm"]["state"] == "read"
        return list(next(w for w in got["workloads"] if w["name"] == "nb")["flags"])

    assert notebook() == ["notebook"]  # the first reading
    quiet = service._quiet[CLUSTER]
    assert set(quiet) == {("ml", "nb-0")}  # train-1 is at 91%
    quiet[("ml", "nb-0")] -= timedelta(minutes=40)
    assert notebook() == ["idle", "notebook"]
    page[0] = DCGM_PAGE.replace('pod="nb-0",container="app"} 0', 'pod="nb-0",container="app"} 80')
    assert notebook() == ["notebook"]
    page[0] = DCGM_PAGE
    assert notebook() == ["notebook"]  # low again, and counted from now

    # Sampling is off, so readings come only when somebody opens the page. Two looks an hour
    # apart are two readings, not an hour of low use: the count starts again.
    service._quiet[CLUSTER][("ml", "nb-0")] -= timedelta(hours=1)
    service._quiet_read[CLUSTER] -= timedelta(hours=1)
    assert notebook() == ["notebook"]


# --- the autoscaler advisor ---------------------------------------------------------------


def pdb(name: str, labels: dict[str, str], allowed: int = 0, **spec: Any) -> dict[str, Any]:
    return {
        "metadata": {"name": name, "namespace": "shop"},
        "spec": {"selector": {"matchLabels": labels}, **spec},
        "status": {
            "disruptionsAllowed": allowed,
            "expectedPods": 2,
            "currentHealthy": 2 if spec else 1,
            "desiredHealthy": 2,
        },
    }


def hpa(name: str, target: str, least: int, most: int, now: int, **metric: Any) -> dict[str, Any]:
    metrics = [{"type": "Resource", "resource": {"name": "cpu", "target": {"type": "Utilization"}}}]
    return {
        "metadata": {"name": name, "namespace": "shop"},
        "spec": {
            "scaleTargetRef": {"kind": "Deployment", "name": target},
            "minReplicas": least,
            "maxReplicas": most,
            "metrics": metrics,
        },
        "status": {"currentReplicas": now, "desiredReplicas": now},
    }


def shop(cluster: Cluster) -> Cluster:
    cluster.put("nodes", node("node-a"), node("node-b"), node("node-c"))
    cluster.put(
        "pods",
        pod("web-1", on="node-a", labels={"app": "web"}),
        pod("web-2", on="node-b", labels={"app": "web"}),
        pod("api-1", on="node-c", labels={"app": "api"}, owner=("ReplicaSet", "api-1a")),
    )
    return cluster


def kinds(found: advisor.Autoscaling) -> list[str]:
    return [a.kind for a in found.advice]


def advise(cluster: Cluster, extra: Extra | None = None) -> advisor.Autoscaling:
    return advisor.advise("c", priced(cluster), extra or Extra())


def test_a_budget_that_never_allows_a_disruption_names_its_nodes() -> None:
    cluster = shop(Cluster())
    cluster.put(
        "poddisruptionbudgets",
        pdb("web", {"app": "web"}, maxUnavailable=0),
        pdb("api", {"app": "api"}, minAvailable=2),
        pdb("fine", {"app": "web"}, allowed=1, maxUnavailable=1),
        pdb("sick", {"app": "api"}),  # allows some, but its pods are not healthy now
    )
    found = advise(cluster)
    by_title = {a.title: a for a in found.advice}
    web = by_title["web never lets a pod be moved"]
    assert web.tone == "blocks" and web.nodes == ["node-a", "node-b"] and web.monthly > 0
    assert "maxUnavailable is 0" in web.text
    assert web.objects[0].kind == "PodDisruptionBudget" and web.objects[0].namespace == "shop"
    api = by_title["api never lets a pod be moved"]
    assert "minAvailable is 2 and it covers 2 pods" in api.text and api.nodes == ["node-c"]
    assert by_title["sick allows no disruption right now"].tone == "limits"
    assert not any("fine" in title for title in by_title)
    assert kinds(found)[:2] == ["pdb_never", "pdb_never"]  # what blocks comes first


def test_pods_and_nodes_marked_to_stay() -> None:
    cluster = shop(Cluster())
    pods = cluster.answers["/api/v1/pods"]
    pods[0]["metadata"]["annotations"] = {"karpenter.sh/do-not-disrupt": "true"}
    pods[1]["metadata"]["annotations"] = {"cluster-autoscaler.kubernetes.io/safe-to-evict": "false"}
    pods.append(pod("debug", on="node-c", owner=None))
    static = pod("etcd", on="node-c", owner=None)
    static["metadata"]["annotations"] = {"kubernetes.io/config.mirror": "x"}
    pods.append(static)
    cluster.answers["/api/v1/nodes"][2]["metadata"]["annotations"] = {
        "cluster-autoscaler.kubernetes.io/scale-down-disabled": "true"
    }
    found = advise(cluster)
    by_kind = {a.kind: a for a in found.advice}
    assert by_kind["pinned_pods"].nodes == ["node-a", "node-b"]
    assert [o.name for o in by_kind["pinned_pods"].objects] == ["web-5d9"]
    assert [o.name for o in by_kind["bare_pods"].objects] == ["debug"]  # not the static pod
    assert by_kind["pinned_nodes"].nodes == ["node-c"]

    # Karpenter moves a pod without a controller, so that is not held against it.
    karpenter = advise(cluster, Extra(nodepools=[{"metadata": {"name": "default"}, "spec": {}}]))
    assert karpenter.autoscaler == "karpenter" and "bare_pods" not in kinds(karpenter)


def test_local_storage_is_only_the_cluster_autoscalers_rule() -> None:
    cluster = shop(Cluster())
    cluster.answers["/api/v1/pods"][0]["spec"]["volumes"] = [{"name": "tmp", "emptyDir": {}}]
    assert "local_storage" not in kinds(advise(cluster))
    cluster.put(
        "deployments", {"metadata": {"name": "cluster-autoscaler", "namespace": "kube-system"}}
    )
    found = advise(cluster)
    assert found.autoscaler == "cluster_autoscaler" and "local_storage" in kinds(found)
    cluster.answers["/api/v1/pods"][0]["metadata"]["annotations"] = {
        "cluster-autoscaler.kubernetes.io/safe-to-evict": "true"
    }
    assert "local_storage" not in kinds(advise(cluster))


def test_karpenter_node_pools() -> None:
    def pool(
        name: str, requirements: list[dict[str, Any]] | None = None, **disruption: Any
    ) -> dict:
        template = {"spec": {"requirements": requirements or []}}
        return {
            "metadata": {"name": name},
            "spec": {"disruption": disruption, "template": template},
        }

    cluster = shop(Cluster())
    cluster.answers["/api/v1/nodes"][0]["metadata"]["labels"]["karpenter.sh/nodepool"] = "frozen"
    pools = [
        pool("frozen", budgets=[{"nodes": "0"}]),
        pool("nights", budgets=[{"nodes": "0", "schedule": "0 9 * * 1-5", "duration": "8h"}]),
        pool("never", consolidateAfter="Never"),
        pool("empty", consolidationPolicy="WhenEmpty"),
        pool(
            "narrow",
            [
                {"key": "karpenter.sh/capacity-type", "operator": "In", "values": ["on-demand"]},
                {
                    "key": "node.kubernetes.io/instance-type",
                    "operator": "In",
                    "values": ["m5.large"],
                },
            ],
        ),
        pool(
            "fine",
            [
                {
                    "key": "karpenter.sh/capacity-type",
                    "operator": "In",
                    "values": ["spot", "on-demand"],
                }
            ],
            consolidationPolicy="WhenEmptyOrUnderutilized",
            budgets=[{"nodes": "10%"}],
        ),
    ]
    found = advise(cluster, Extra(nodepools=pools))
    said = {(a.kind, a.objects[0].name) for a in found.advice}
    assert said == {
        ("pool_never", "frozen"),
        ("pool_window", "nights"),
        ("pool_never", "never"),
        ("pool_empty_only", "empty"),
        ("pool_on_demand", "narrow"),
        ("pool_few_types", "narrow"),
    }
    frozen = next(a for a in found.advice if a.objects[0].name == "frozen")
    assert frozen.nodes == ["node-a"] and frozen.monthly > 0 and frozen.tone == "blocks"


def test_autoscalers_that_cannot_do_their_work() -> None:
    cluster = shop(Cluster())
    cluster.put(
        "pods",
        pod("web-1", labels={"app": "web"}, owner=("Deployment", "web")),
        pod("api-1", owner=("Deployment", "api"), containers=[container(cpu=None)]),
        pod("job-1", owner=("Deployment", "sized")),
    )
    cluster.put(
        "horizontalpodautoscalers",
        hpa("web", "web", 2, 10, 10),
        hpa("api", "api", 1, 5, 2),
        hpa("pinned", "web", 3, 3, 3),
        hpa("sized", "sized", 1, 5, 2),
        hpa("fine", "web", 1, 5, 2),
    )
    vpa = {
        "metadata": {"name": "sized", "namespace": "shop"},
        "spec": {"targetRef": {"kind": "Deployment", "name": "sized"}},
    }
    off = {
        "metadata": {"name": "web", "namespace": "shop"},
        "spec": {
            "targetRef": {"kind": "Deployment", "name": "web"},
            "updatePolicy": {"updateMode": "Off"},
        },
    }
    found = advise(cluster, Extra(vpas=[vpa, off]))
    by_kind = {a.kind: [o.name for o in a.objects] for a in found.advice if a.objects}
    assert by_kind == {
        "hpa_no_request": ["api"],
        "hpa_and_vpa": ["sized"],
        "hpa_at_max": ["web"],
        "hpa_fixed": ["pinned"],
    }


def test_no_autoscaler_is_said_only_when_much_is_idle() -> None:
    cluster = shop(Cluster())
    found = advise(cluster)
    assert found.autoscaler == "none" and found.idle_share > 0.3
    assert kinds(found) == ["no_autoscaler"]
    assert "does not show up" in found.advice[0].text  # a managed one cannot be seen

    full = Cluster()
    full.put("nodes", node("node-a"), node("node-b"))
    full.put(
        "pods",
        pod("a", on="node-a", containers=[container(cpu="3500m", memory="14Gi")]),
        pod("b", on="node-b", containers=[container(cpu="3500m", memory="14Gi")]),
    )
    assert kinds(advise(full)) == []


def test_the_advisor_reads_what_the_cluster_has(client: TestClient, cost_cluster: Cluster) -> None:
    shop(cost_cluster)
    cost_cluster.put("poddisruptionbudgets", pdb("web", {"app": "web"}, maxUnavailable=0))
    cost_cluster.serve(
        advisor.NODEPOOLS[0],
        [{"metadata": {"name": "default"}, "spec": {"disruption": {"consolidateAfter": "Never"}}}],
    )
    member(client, "dev", ["shop"])
    got = client.get("/api/v1/cost/autoscaling", params={"cluster_id": CLUSTER})
    assert got.status_code == 200, got.text
    found = got.json()
    assert found["autoscaler"] == "karpenter"
    assert [a["kind"] for a in found["advice"]] == ["pdb_never", "pool_never"]
