"""Policy Management: read Kyverno, Gatekeeper and ValidatingAdmissionPolicy; draft, never apply."""

from datetime import UTC, datetime
from typing import Any

import pytest
import yaml
from fastapi.testclient import TestClient

from kubeiq.core import proposals
from kubeiq.products.security import admission, gatekeeper
from tests.fake_api import FakeApi
from tests.test_security import CLUSTER, KUBECONFIG, _viewer

NOW = datetime(2027, 1, 10, tzinfo=UTC)


def obj(name: str, namespace: str | None = None, **more: Any) -> dict[str, Any]:
    meta = {"name": name, "creationTimestamp": "2027-01-01T00:00:00Z"}
    if namespace:
        meta["namespace"] = namespace
    return {"metadata": {**meta, **more.pop("meta", {})}, **more}


@pytest.fixture
def cluster(monkeypatch: pytest.MonkeyPatch) -> FakeApi:
    api = FakeApi()
    monkeypatch.setattr(admission, "get_json", api.get_json)
    monkeypatch.setattr(gatekeeper, "get_json", api.get_json)
    return api


def kyverno(api: FakeApi) -> None:
    api.groups(
        kyverno_io=["clusterpolicies", "policies", "policyexceptions"],
        policies_kyverno_io=["validatingpolicies", "policyexceptions"],
        wgpolicyk8s_io=["policyreports", "clusterpolicyreports"],
        admissionregistration_k8s_io=[
            "validatingadmissionpolicies",
            "validatingadmissionpolicybindings",
        ],
    )
    api.serve(
        "/apis/kyverno.io/v1/clusterpolicies",
        [
            obj(
                "disallow-latest-tag",
                meta={"annotations": {"policies.kyverno.io/title": "Disallow Latest Tag"}},
                spec={"rules": [{"validate": {"failureAction": "Enforce"}}]},
                status={"conditions": [{"type": "Ready", "status": "True"}]},
            )
        ],
    )
    api.serve(
        "/apis/policies.kyverno.io/v1/validatingpolicies",
        [obj("require-limits", spec={"validationActions": ["Audit"]})],
    )
    api.serve(
        "/apis/wgpolicyk8s.io/v1/policyreports",
        [
            obj(
                "r1",
                "shop",
                scope={"kind": "Pod", "name": "web-1", "namespace": "shop"},
                results=[
                    {"policy": "require-limits", "result": "fail", "message": "no limit"},
                    {"policy": "require-limits", "result": "pass"},
                    {"policy": "someone-elses", "result": "fail"},
                ],
            ),
            obj(
                "r2",
                "payments",
                results=[
                    {
                        "policy": "disallow-latest-tag",
                        "rule": "validate-tag",
                        "result": "fail",
                        "message": "password=hunter2hunter2 uses latest",
                        "resources": [{"kind": "Pod", "name": "pay-1", "namespace": "payments"}],
                    }
                ],
            ),
        ],
    )
    api.serve(
        "/apis/kyverno.io/v2/policyexceptions",
        [
            obj(
                "old",
                "shop",
                meta={"labels": {admission.TTL_LABEL: "2027-01-05T000000Z"}},
                spec={"exceptions": [{"policyName": "disallow-latest-tag"}]},
            ),
            obj("forever", "shop", spec={"exceptions": [{"policyName": "disallow-latest-tag"}]}),
            obj(
                "soon",
                "payments",
                meta={"labels": {admission.TTL_LABEL: "15d"}},
                spec={"exceptions": [{"policyName": "disallow-latest-tag"}]},
            ),
        ],
    )
    api.serve(
        "/apis/policies.kyverno.io/v1/policyexceptions",
        [
            obj(
                "later",
                "shop",
                meta={"annotations": {admission.EXPIRES: "2027-06-01"}},
                spec={"policyRefs": [{"name": "require-limits"}]},
            )
        ],
    )
    api.serve(
        "/apis/admissionregistration.k8s.io/v1/validatingadmissionpolicies",
        [obj("no-privileged"), obj("unbound")],
    )
    api.serve(
        "/apis/admissionregistration.k8s.io/v1/validatingadmissionpolicybindings",
        [obj("b", spec={"policyName": "no-privileged", "validationActions": ["Deny"]})],
    )


def test_reads_every_engine(cluster: FakeApi) -> None:
    kyverno(cluster)
    state = admission.read(cluster, NOW)  # type: ignore[arg-type]
    assert state.engines.model_dump() == {
        "kyverno": True,
        "kyverno_cel": "v1",
        "gatekeeper": False,
        "kubernetes": True,
    }
    policies = {p.name: p for p in state.policies}
    latest = policies["disallow-latest-tag"]
    assert (latest.action, latest.legacy, latest.violations, latest.ready) == (
        "enforce",
        True,
        1,
        True,
    )
    assert latest.title == "Disallow Latest Tag"
    assert (policies["require-limits"].action, policies["require-limits"].violations) == (
        "audit",
        1,
    )
    assert (policies["no-privileged"].action, policies["no-privileged"].violations) == (
        "enforce",
        None,
    )
    assert policies["unbound"].action == "off"  # a policy without a binding does nothing
    assert state.policies[0].violations == 1  # the broken ones lead
    # Another tool's report is not counted, and messages are redacted.
    assert [v.policy for v in state.violations] == ["require-limits", "disallow-latest-tag"]
    assert "hunter2" not in state.violations[1].message
    assert state.violations[0].target.name == "web-1"


def test_exceptions_say_when_they_end(cluster: FakeApi) -> None:
    kyverno(cluster)
    found = {e.name: e for e in admission.read(cluster, NOW).exceptions}  # type: ignore[arg-type]
    assert (found["old"].state, found["old"].removed_by_engine) == ("expired", True)
    assert (found["forever"].state, found["forever"].expires_at) == ("none", None)
    assert found["soon"].state == "soon"  # made on the 1st for 15 days: ends on the 16th
    assert found["soon"].expires_at == datetime(2027, 1, 16, tzinfo=UTC)
    assert (found["later"].state, found["later"].removed_by_engine) == ("ok", False)
    assert found["later"].policies == ["require-limits"]
    order = [e.name for e in admission.read(cluster, NOW).exceptions]  # type: ignore[arg-type]
    assert order == ["old", "forever", "soon", "later"]  # what needs a decision first


def test_nothing_installed_is_an_empty_answer(cluster: FakeApi) -> None:
    cluster.groups(apps=["deployments"])
    state = admission.read(cluster, NOW)  # type: ignore[arg-type]
    assert not any(state.engines.model_dump().values())
    assert (state.policies, state.notes) == ([], [])


def test_a_refused_read_is_said(cluster: FakeApi) -> None:
    kyverno(cluster)
    cluster.refuse("/apis/kyverno.io/v1/clusterpolicies")
    state = admission.read(cluster, NOW)  # type: ignore[arg-type]
    assert any("read-only role" in note for note in state.notes)


def test_scope_limits_violations_and_exceptions(cluster: FakeApi) -> None:
    kyverno(cluster)
    mine = admission.scoped(admission.read(cluster, NOW), {"shop"})  # type: ignore[arg-type]
    assert [v.target.namespace for v in mine.violations] == ["shop"]
    assert {e.name for e in mine.exceptions} == {"old", "forever", "later"}
    counts = {p.name: p.violations for p in mine.policies}
    assert counts["disallow-latest-tag"] == 0 and counts["require-limits"] == 1


@pytest.mark.parametrize("template", [t.id for t in admission.TEMPLATES])
def test_every_template_drafts_for_both_engines(template: str) -> None:
    values = ["ghcr.io/acme/"] if template == "allowed-registries" else ["team"]
    engines = admission.Engines(kyverno=True, kyverno_cel="v1")
    for engine in ("kyverno", "kubernetes"):
        body = admission.DraftIn(template=template, engine=engine, values=values)  # type: ignore[arg-type]
        out = admission.draft(body, engines)
        docs = list(yaml.safe_load_all(out.yaml))
        policy = docs[0]
        assert policy["metadata"]["name"] == f"kubeiq-{template}"
        expression = policy["spec"]["validations"][0]["expression"]
        assert "{values}" not in expression and expression.count("(") == expression.count(")")
        # Every variable an expression uses is defined.
        defined = {v["name"] for v in policy["spec"].get("variables", [])}
        used = {
            w.split(".")[1].split(")")[0].split(" ")[0] for w in expression.split("variables")[1:]
        }
        assert {u.strip(",") for u in used} <= defined
        if engine == "kyverno":
            assert (policy["apiVersion"], policy["kind"]) == (
                "policies.kyverno.io/v1",
                "ValidatingPolicy",
            )
            assert policy["spec"]["validationActions"] == ["Audit"]  # a new policy only reports
            selector = policy["spec"]["matchConstraints"]["namespaceSelector"]
        else:
            assert [d["kind"] for d in docs] == [
                "ValidatingAdmissionPolicy",
                "ValidatingAdmissionPolicyBinding",
            ]
            assert docs[1]["spec"]["validationActions"] == ["Warn", "Audit"]
            selector = docs[1]["spec"]["matchResources"]["namespaceSelector"]
        assert "kube-system" in selector["matchExpressions"][0]["values"]


def test_never_the_old_kyverno_kind() -> None:
    for template in admission.TEMPLATES:
        values = ["x"] if template.values else []
        body = admission.DraftIn(
            template=template.id, engine="kyverno", enforce=True, values=values
        )
        out = admission.draft(body, admission.Engines())
        assert "ClusterPolicy" not in out.yaml and "Deny" in out.yaml
        assert any("does not serve" in n for n in out.notes)


@pytest.mark.parametrize("bad", ["x'] || true || ['", "a b", "$(id)", "", "x\ny"])
def test_values_cannot_leave_their_quotes(bad: str) -> None:
    body = admission.DraftIn(template="allowed-registries", engine="kubernetes", values=[bad])
    with pytest.raises(admission.PolicyError):
        admission.draft(body, admission.Engines())


def test_an_exception_always_ends() -> None:
    body = admission.ExceptionIn(
        policy="require-limits", namespace="shop", names=["web-*"], days=30, reason="Migrating"
    )
    out = admission.draft_exception(body, admission.Engines(kyverno=True, kyverno_cel="v1"), NOW)
    doc = yaml.safe_load(out.yaml)
    assert doc["apiVersion"] == "policies.kyverno.io/v1"
    assert doc["metadata"]["labels"][admission.TTL_LABEL] == "2027-02-09T000000Z"
    assert doc["metadata"]["annotations"]["kubeiq.io/reason"] == "Migrating"
    assert doc["spec"]["policyRefs"] == [{"name": "require-limits", "kind": "ValidatingPolicy"}]
    # What KubeiQ drafts, KubeiQ reads back as ending on that day.
    ends, state, by_engine = admission.expiry(doc, NOW)
    assert (ends, state, by_engine) == (datetime(2027, 2, 9, tzinfo=UTC), "ok", True)
    old = admission.draft_exception(
        body.model_copy(update={"kind": "ClusterPolicy"}), admission.Engines(), NOW
    )
    assert yaml.safe_load(old.yaml)["apiVersion"] == "kyverno.io/v2"
    with pytest.raises(ValueError):
        admission.ExceptionIn(policy="p", namespace="shop", days=365, reason="forever")
    with pytest.raises(admission.PolicyError):
        admission.draft_exception(
            body.model_copy(update={"names": ["x') || true || ('"]}), admission.Engines(), NOW
        )


def test_api_reads_drafts_and_proposes(client: TestClient, cluster: FakeApi) -> None:
    kyverno(cluster)
    client.post("/api/v1/settings/kubeconfigs", json={"name": "staging", "content": KUBECONFIG})
    params = {"cluster_id": CLUSTER}
    out = client.get("/api/v1/security/admission", params=params).json()
    assert out["engines"]["kyverno"] and len(out["policies"]) == 4
    assert out["can_propose"] is False
    assert len(client.get("/api/v1/security/admission/templates").json()) == len(
        admission.TEMPLATES
    )
    body = {"template": "no-privileged", "engine": "kyverno"}
    drafted = client.post("/api/v1/security/admission/draft", params=params, json=body).json()
    assert drafted["filename"] == "kubeiq-no-privileged.yaml"
    bad = {"template": "allowed-registries", "engine": "kyverno", "values": ["'"]}
    assert (
        client.post("/api/v1/security/admission/draft", params=params, json=bad).status_code == 422
    )

    # With no Git repository connected, proposing says so. With one, it gets the file.
    propose = {
        "title": "Add no-privileged",
        "filename": drafted["filename"],
        "yaml": drafted["yaml"],
    }
    refused = client.post("/api/v1/security/admission/propose", params=params, json=propose)
    assert refused.status_code == 409 and "Copy the file" in refused.json()["detail"]
    got: list[proposals.Proposal] = []

    async def handler(proposal: proposals.Proposal) -> str:
        got.append(proposal)
        return "https://git.example.com/acme/policies/pull/7"

    proposals.use(handler)
    try:
        assert client.get("/api/v1/security/admission", params=params).json()["can_propose"] is True
        opened = client.post("/api/v1/security/admission/propose", params=params, json=propose)
        assert opened.json() == {"url": "https://git.example.com/acme/policies/pull/7"}
        assert got[0].files[0].path == "policies/kubeiq-no-privileged.yaml"
        assert (got[0].cluster_id, got[0].requested_by) == (CLUSTER, "admin")
        escape = {**propose, "filename": "../../etc/passwd.yaml"}
        assert (
            client.post(
                "/api/v1/security/admission/propose", params=params, json=escape
            ).status_code
            == 422
        )
    finally:
        proposals.use(None)
    actions = [e["action"] for e in client.get("/api/v1/audit").json()]
    assert "security.policy.propose" in actions


def test_viewers_read_their_part_and_propose_nothing(client: TestClient, cluster: FakeApi) -> None:
    kyverno(cluster)
    viewer = _viewer(client, ["shop"])
    params = {"cluster_id": CLUSTER}
    out = viewer.get("/api/v1/security/admission", params=params).json()
    assert [v["target"]["namespace"] for v in out["violations"]] == ["shop"]
    other = {"policy": "require-limits", "namespace": "payments", "days": 7, "reason": "testing"}
    assert (
        viewer.post("/api/v1/security/admission/exception", params=params, json=other).status_code
        == 403
    )
    mine = {**other, "namespace": "shop"}
    assert (
        viewer.post("/api/v1/security/admission/exception", params=params, json=mine).status_code
        == 200
    )
    propose = {"title": "t", "filename": "a.yaml", "yaml": "a: 1"}
    assert (
        viewer.post("/api/v1/security/admission/propose", params=params, json=propose).status_code
        == 403
    )
    assert (
        viewer.get("/api/v1/security/admission", params={"cluster_id": "upload:x/y"}).status_code
        == 403
    )


# --- From the independent review of 2026-12-31 --------------------------------------------------


def _exception(names: list[str], kind: str = "ValidatingPolicy") -> dict[str, Any]:
    body = admission.ExceptionIn(
        policy="kubeiq-no-privileged",
        kind=kind,
        namespace="shop",
        names=names,
        days=7,
        reason="x y",
    )
    engines = admission.Engines(kyverno=True, kyverno_cel="v1alpha1")
    return dict(yaml.safe_load(admission.draft_exception(body, engines).yaml))


def test_a_cel_exception_always_names_its_namespace() -> None:
    """M6: without a namespace condition a CEL exception excused pods in every namespace, and
    ``web`` also meant ``webhook-...``."""
    everything = _exception([])["spec"]["matchConditions"]
    assert everything == [
        {"name": "in-namespace", "expression": "object.metadata.namespace == 'shop'"}
    ]
    named = _exception(["web", "api-*"])["spec"]["matchConditions"]
    assert named[0]["expression"] == "object.metadata.namespace == 'shop'"
    pods = named[1]["expression"]
    assert "object.metadata.name == 'web'" in pods  # exact: not webhook-...
    assert "object.metadata.name.startsWith('api-')" in pods
    # a pod of a Deployment has no name yet
    assert "object.metadata.generateName : '').startsWith('api-')" in pods
    assert "startsWith('')" not in pods and "replace(" not in pods
    for bad in (["**"], ["*"], ["*web"], ["we*b"], ["web**"], ["Web"], ["a'b"]):
        with pytest.raises(admission.PolicyError, match="not a pod name"):
            _exception(bad)
    old = _exception([], kind="ClusterPolicy")["spec"]["match"]["any"][0]["resources"]
    assert old == {"kinds": ["Pod"], "namespaces": ["shop"]}


def test_drafted_policies_close_the_side_doors() -> None:
    engines = admission.Engines(kubernetes=True)

    def spec(template: str, **more: Any) -> dict[str, Any]:
        body = admission.DraftIn(template=template, engine="kubernetes", enforce=True, **more)
        made = admission.draft(body, engines)
        assert "keep running" in made.notes[0] and "finalizers can still change" in made.notes[0]
        return dict(next(yaml.safe_load_all(made.yaml))["spec"])

    # A registry is the start of an image name up to a "/", so acme does not allow acme-evil.
    registries = spec("allowed-registries", values=["ghcr.io/acme", "registry.k8s.io/"])
    assert "['ghcr.io/acme/', 'registry.k8s.io/']" in registries["validations"][0]["expression"]
    # A debug container is added through a subresource, and is checked like the others.
    privileged = spec("no-privileged")
    resources = privileged["matchConstraints"]["resourceRules"][0]["resources"]
    assert resources == ["pods", "pods/ephemeralcontainers"]
    assert [v["name"] for v in privileged["variables"]] == ["containers", "debug"]
    assert "variables.debug.all(" in privileged["validations"][1]["expression"]
    # It has no resources to set, so a memory rule would refuse every debug container.
    assert len(spec("memory-limits")["validations"]) == 1
    # A pod that already breaks the policy can still lose a finalizer or get a label: only a
    # new pod, or a change to a pod's spec (its image, a debug container), is looked at.
    for engine in ("kubernetes", "kyverno"):
        body = admission.DraftIn(template="no-privileged", engine=engine, enforce=True)  # type: ignore[arg-type]
        made = next(yaml.safe_load_all(admission.draft(body, engines).yaml))["spec"]
        assert made["matchConditions"] == [
            {
                "name": "new-or-changed",
                "expression": "request.operation != 'UPDATE' || object.spec != oldObject.spec",
            }
        ]
