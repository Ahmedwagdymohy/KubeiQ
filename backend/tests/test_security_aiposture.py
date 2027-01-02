"""AI workloads: what they are and what each could reach (ADR 0076)."""

from typing import Any

import pytest
import yaml
from fastapi.testclient import TestClient

from kubeiq.network.models import Direction, NetworkCoverage, WorkloadCoverage
from kubeiq.products.security import admission, aiposture
from tests.fake_api import FakeApi
from tests.test_security import CLUSTER, KUBECONFIG, _viewer

RBAC = "/apis/rbac.authorization.k8s.io/v1"


def workload(
    name: str, namespace: str = "ai", image: str = "nginx:1.27", **spec: Any
) -> dict[str, Any]:
    labels = spec.pop("labels", {"app": name})
    container = {"name": "app", "image": image, **spec.pop("container", {})}
    return {
        "metadata": {"name": name, "namespace": namespace},
        "spec": {
            "template": {
                "metadata": {"labels": labels},
                "spec": {"containers": [container], **spec},
            }
        },
    }


def binding(
    account: str, role: str, namespace: str | None = "ai", kind: str = "Role"
) -> dict[str, Any]:
    meta = {"name": f"{account}-{role}", **({"namespace": namespace} if namespace else {})}
    subject = {"kind": "ServiceAccount", "name": account, "namespace": "ai"}
    return {"metadata": meta, "subjects": [subject], "roleRef": {"kind": kind, "name": role}}


def role(name: str, namespace: str | None, *rules: dict[str, Any]) -> dict[str, Any]:
    return {
        "metadata": {"name": name, **({"namespace": namespace} if namespace else {})},
        "rules": list(rules),
    }


@pytest.fixture
def cluster(monkeypatch: pytest.MonkeyPatch) -> FakeApi:
    api = FakeApi()
    monkeypatch.setattr(aiposture, "get_json", api.get_json)
    for resource in ("deployments", "statefulsets", "daemonsets"):
        api.serve(f"/apis/apps/v1/{resource}", [])
    for resource in ("roles", "clusterroles", "rolebindings", "clusterrolebindings"):
        api.serve(f"{RBAC}/{resource}", [])
    api.groups(apps=["deployments"])
    return api


def coverage(**egress: str) -> Any:
    def read(_api: Any) -> NetworkCoverage:
        rows = [
            WorkloadCoverage(
                kind="Deployment",
                name=n,
                namespace="ai",
                ingress=Direction(state="none"),
                egress=Direction(state=s),
            )  # type: ignore[arg-type]
            for n, s in egress.items()
        ]
        return NetworkCoverage(workloads=rows)

    return read


@pytest.mark.parametrize(
    ("name", "image", "extra", "expected"),
    [
        ("github-mcp", "ghcr.io/github/github-mcp-server:1", {}, "mcp-server"),
        ("tools", "docker.io/mcp/fetch:latest", {}, "mcp-server"),
        ("llm", "vllm/vllm-openai:v0.9", {}, "model-server"),
        ("local", "localhost:5000/ollama/ollama:0.5", {}, "model-server"),
        (
            "support-bot",
            "ghcr.io/acme/bot:2",
            {"container": {"env": [{"name": "OPENAI_API_KEY", "value": "x"}]}},
            "agent",
        ),
        ("flows", "langchain/langgraph-api:3.12", {}, "agent"),
        ("tagged", "ghcr.io/acme/thing:1", {"labels": {aiposture.ROLE_LABEL: "agent"}}, "agent"),
        (
            "trainer",
            "ghcr.io/acme/train:1",
            {"container": {"resources": {"limits": {"nvidia.com/gpu": "2"}}}},
            "gpu",
        ),
        ("web", "nginx:1.27", {}, None),
        ("mcpherson-api", "ghcr.io/acme/mcpherson:1", {}, None),  # a name, not the protocol
    ],
)
def test_what_a_workload_is(
    name: str, image: str, extra: dict[str, Any], expected: str | None
) -> None:
    obj = workload(name, image=image, **extra)
    template = obj["spec"]["template"]
    found = aiposture.classify(name, template["metadata"]["labels"], template["spec"])
    assert (found[0] if found else None) == expected


def test_an_agent_with_everything_wrong(cluster: FakeApi) -> None:
    bad = workload(
        "support-bot",
        image="ghcr.io/acme/bot:2",
        serviceAccountName="bot",
        volumes=[
            {"name": "m", "hostPath": {"path": "/var/models"}},
            {"name": "s", "secret": {"secretName": "tls"}},
        ],
        container={
            "securityContext": {"privileged": True},
            "env": [
                {
                    "name": "ANTHROPIC_API_KEY",
                    "valueFrom": {"secretKeyRef": {"name": "llm", "key": "k"}},
                },
                {"name": "PLAIN", "value": "never-read"},
            ],
        },
    )
    cluster.serve("/apis/apps/v1/deployments", [bad, workload("web")])
    cluster.serve(
        f"{RBAC}/clusterroles",
        [role("cluster-admin", None, {"apiGroups": ["*"], "resources": ["*"], "verbs": ["*"]})],
    )
    cluster.serve(
        f"{RBAC}/clusterrolebindings", [binding("bot", "cluster-admin", None, "ClusterRole")]
    )
    out = aiposture.read(cluster, coverage(**{"support-bot": "none"}), lambda _api: set())  # type: ignore[arg-type]
    assert [w.name for w in out.workloads] == ["support-bot"]  # the web server is not listed
    bot = out.workloads[0]
    assert (bot.role, bot.service_account, bot.secrets) == ("agent", "bot", 2)
    ids = [c.id for c in bot.checks]
    assert ids[:2] == ["sa-admin", "privileged"]  # the worst lead
    assert {"egress-open", "host-path", "root", "secret-env"} <= set(ids)
    assert "sa-secrets" not in ids  # said once: admin covers it
    egress = next(c for c in bot.checks if c.id == "egress-open")
    policy = yaml.safe_load(egress.fix_yaml or "")
    assert policy["spec"]["podSelector"] == {"matchLabels": {"app": "support-bot"}}
    assert policy["spec"]["policyTypes"] == ["Egress"] and len(policy["spec"]["egress"]) == 1
    assert "never-read" not in out.model_dump_json()  # names of variables only, never values


def test_a_careful_agent_has_nothing_to_fix(cluster: FakeApi) -> None:
    good = workload(
        "careful",
        image="ghcr.io/acme/careful-mcp:1",
        serviceAccountName="careful",
        automountServiceAccountToken=False,
        securityContext={"runAsNonRoot": True},
    )
    cluster.serve("/apis/apps/v1/deployments", [good])
    out = aiposture.read(cluster, coverage(careful="limited"), lambda _api: set())  # type: ignore[arg-type]
    assert out.workloads[0].role == "mcp-server" and out.workloads[0].checks == []


def test_service_account_reach(cluster: FakeApi) -> None:
    reads = {"apiGroups": [""], "resources": ["secrets"], "verbs": ["get"]}
    runs = {"apiGroups": [""], "resources": ["pods/exec"], "verbs": ["create"]}
    cluster.serve(f"{RBAC}/roles", [role("reader", "ai", reads), role("runner", "other", runs)])
    cluster.serve(f"{RBAC}/rolebindings", [binding("a", "reader"), binding("a", "runner", "other")])
    rbac = aiposture.Rbac(
        lambda group, resource, version="v1": cluster.get_json(
            None, f"/apis/{group}/{version}/{resource}"
        )["items"]
    )
    mine = rbac.reach("ai", "a")
    assert (mine.secrets, mine.exec, mine.admin) == (
        True,
        False,
        False,
    )  # the other namespace's role is not its
    assert rbac.reach("ai", "b").any_rule is False
    # A wildcard in a namespaced role is not the cluster.
    wide = aiposture.reach_of(
        [{"apiGroups": ["*"], "resources": ["*"], "verbs": ["*"]}], cluster_wide=False
    )
    assert (wide.admin, wide.secrets, wide.exec) == (False, True, True)


def test_exposed_model_servers_and_unreadable_parts(cluster: FakeApi) -> None:
    cluster.serve(
        "/apis/apps/v1/deployments",
        [workload("llm", image="ollama/ollama:0.5", securityContext={"runAsNonRoot": True})],
    )
    cluster.refuse(f"{RBAC}/roles")

    def broken(_api: Any) -> NetworkCoverage:
        raise RuntimeError("no")

    out = aiposture.read(cluster, broken, lambda _api: {"Deployment/ai/llm"})  # type: ignore[arg-type]
    assert [c.id for c in out.workloads[0].checks] == ["exposed"]
    assert len(out.notes) == 2  # roles and network policies: said, not guessed


def test_declared_by_an_operator(cluster: FakeApi) -> None:
    cluster.groups(kagent_dev=["agents"], apps=["deployments"])
    cluster.serve(
        "/apis/kagent.dev/v1/agents",
        [{"kind": "Agent", "metadata": {"name": "k8s-agent", "namespace": "kagent"}}],
    )
    out = aiposture.read(cluster)  # type: ignore[arg-type]
    assert [(d.kind, d.name, d.role) for d in out.declared] == [("Agent", "k8s-agent", "agent")]


def test_the_ai_policy_pack_is_scoped_by_label() -> None:
    pack = [t for t in admission.TEMPLATES if t.pack == "ai"]
    assert len(pack) == 3
    for template in pack:
        body = admission.DraftIn(
            template=template.id, engine="kubernetes", labels={aiposture.ROLE_LABEL: "agent"}
        )
        out = admission.draft(body, admission.Engines())
        _, bound = list(yaml.safe_load_all(out.yaml))
        assert bound["spec"]["matchResources"]["objectSelector"] == {
            "matchLabels": {aiposture.ROLE_LABEL: "agent"}
        }
        assert any("Only pods with" in n for n in out.notes)
        kyverno = admission.draft(
            body.model_copy(update={"engine": "kyverno"}), admission.Engines()
        )
        assert "objectSelector" in yaml.safe_load(kyverno.yaml)["spec"]["matchConstraints"]
    with pytest.raises(admission.PolicyError):
        bad = admission.DraftIn(template=pack[0].id, engine="kubernetes", labels={"a b": "c"})
        admission.draft(bad, admission.Engines())


def test_api_follows_namespaces(
    client: TestClient, cluster: FakeApi, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kubeiq.products.security import api as security_api

    monkeypatch.setattr(security_api, "network_coverage", coverage())
    monkeypatch.setattr(security_api.exposure, "exposed_workloads", lambda _api: set())
    cluster.serve(
        "/apis/apps/v1/deployments", [workload("a-mcp", "shop"), workload("b-mcp", "payments")]
    )
    viewer = _viewer(client, ["shop"])
    params = {"cluster_id": CLUSTER}
    everything = client.get("/api/v1/security/ai", params=params).json()["workloads"]
    assert sorted(w["name"] for w in everything) == ["a-mcp", "b-mcp"]
    assert [
        w["name"] for w in viewer.get("/api/v1/security/ai", params=params).json()["workloads"]
    ] == ["a-mcp"]
    assert KUBECONFIG
