"""Apply Fix: which changes the rules offer, and planning them on the live object."""

from copy import deepcopy
from datetime import UTC, datetime
from typing import Any

import pytest

from kubeiq.agent.diagnosis import AgentAnswer, from_agent, from_rules
from kubeiq.collectors.models import EvidenceBundle, Scope
from kubeiq.detectors.changes import (
    SetEnv,
    SetImage,
    SetIngressBackend,
    SetProbePort,
    SetResource,
    SetScaleTarget,
    SetSelector,
    Target,
)
from kubeiq.detectors.correlate import correlate
from kubeiq.detectors.models import Certainty, Finding, Severity
from kubeiq.fixes import live, plan
from tests.fake_cluster import _apply

WEB = Target(kind="Deployment", namespace="shop", name="web")


def deployment() -> dict[str, Any]:
    return {
        "apiVersion": "apps/v1",
        "kind": "Deployment",
        "metadata": {
            "name": "web",
            "namespace": "shop",
            "uid": "u1",
            "resourceVersion": "7",
            "annotations": {live._LAST_APPLIED: '{"password": "hunter2"}'},
        },
        "spec": {
            "template": {
                "spec": {
                    "containers": [
                        {"name": "side", "image": "envoy:1"},
                        {
                            "name": "app",
                            "image": "reg.io:5000/team/web:bad",
                            "env": [{"name": "LOG_LEVEL", "value": "info"}],
                            "resources": {"limits": {"memory": "64Mi"}},
                            "readinessProbe": {"httpGet": {"path": "/", "port": 8081}},
                        },
                    ],
                    "initContainers": [{"name": "wait", "image": "busybox:1"}],
                }
            }
        },
        "status": {"replicas": 1},
    }


def applied(obj: dict[str, Any], edits: list[plan.Edit]) -> dict[str, Any]:
    ops, wanted = plan.patch(obj, edits)
    assert ops[0]["value"] == "u1" and ops[1]["value"] == "7"  # bound to what was read
    result = deepcopy(obj)
    _apply(result, ops)
    assert result == wanted  # the patch and the object KubeiQ expects agree
    return result


def undone(obj: dict[str, Any], edits: list[plan.Edit]) -> dict[str, Any]:
    back = [plan.Edit(at=e.at, before=e.after, after=e.before) for e in reversed(edits)]
    return applied(obj, back)


def app(obj: dict[str, Any], index: int = 1) -> dict[str, Any]:
    return dict(obj["spec"]["template"]["spec"]["containers"][index])


def test_image_changes_only_the_tag_of_the_named_container() -> None:
    change = SetImage(
        target=WEB, container="app", was="reg.io:5000/team/web:bad", image="reg.io:5000/team/web:2"
    )
    planned = plan.plan(change, deployment(), None)
    result = applied(deployment(), planned.edits)
    assert app(result)["image"] == "reg.io:5000/team/web:2"
    assert app(result, 0) == app(deployment(), 0)
    assert undone(result, planned.edits) == deployment()


def test_an_image_of_another_repository_is_never_planned() -> None:
    change = SetImage(
        target=WEB, container="app", was="reg.io:5000/team/web:bad", image="evil.io/web:2"
    )
    with pytest.raises(plan.PlanError, match="repository"):
        plan.plan(change, deployment(), None)


@pytest.mark.parametrize("tag", ["", " ", "<existing-tag>", "a b", "x@sha256:1", "../x", "a\nb"])
def test_a_tag_is_validated(tag: str) -> None:
    change = SetImage(target=WEB, container="app", was="reg.io:5000/team/web:bad")
    with pytest.raises(plan.PlanError):
        plan.plan(change, deployment(), tag)
    assert plan.plan(change, deployment(), "2.1").edits[0].after == "reg.io:5000/team/web:2.1"


def test_env_is_added_with_or_without_a_list_and_never_overwrites() -> None:
    change = SetEnv(target=WEB, container="app", name="DATABASE_URL")
    planned = plan.plan(change, deployment(), "postgres://u:p@db/x")
    assert "postgres" not in planned.summary
    result = applied(deployment(), planned.edits)
    assert app(result)["env"][-1] == {"name": "DATABASE_URL", "value": "postgres://u:p@db/x"}
    assert undone(result, planned.edits) == deployment()

    bare = SetEnv(target=WEB, container="wait", init=True, name="DATABASE_URL")
    result = applied(deployment(), plan.plan(bare, deployment(), "x").edits)
    assert result["spec"]["template"]["spec"]["initContainers"][0]["env"] == [
        {"name": "DATABASE_URL", "value": "x"}
    ]
    with pytest.raises(plan.PlanError) as stale:
        plan.plan(SetEnv(target=WEB, container="app", name="LOG_LEVEL"), deployment(), "debug")
    assert stale.value.stale


@pytest.mark.parametrize("value", [None, "", "  ", "<database-url>", "a\nb", "a\x00", "x" * 4097])
def test_env_values_are_validated(value: str | None) -> None:
    change = SetEnv(target=WEB, container="app", name="DATABASE_URL")
    with pytest.raises(plan.PlanError) as refused:
        plan.plan(change, deployment(), value)
    assert not value or value.strip() == "" or value not in str(refused.value)


def test_resources_create_missing_parents_and_compare_amounts() -> None:
    limit = SetResource(
        target=WEB,
        container="app",
        section="limits",
        resource="memory",
        was="64Mi",
        value="256Mi",
    )
    planned = plan.plan(limit, deployment(), None)
    result = applied(deployment(), planned.edits)
    assert app(result)["resources"]["limits"] == {"memory": "256Mi"}

    every = SetResource(target=WEB, section="requests", resource="cpu", value="100m")
    planned = plan.plan(every, deployment(), None)
    result = applied(deployment(), planned.edits)
    assert app(result, 0)["resources"] == {"requests": {"cpu": "100m"}}
    assert app(result)["resources"]["requests"] == {"cpu": "100m"}
    assert plan.same("1000m", "1", quantity=True) and not plan.same("1000m", "1")


@pytest.mark.parametrize("value", ["", "0", "-1", "lots", "1e9", "5 Gi", "<lower-value>"])
def test_quantities_are_validated(value: str) -> None:
    change = SetResource(target=WEB, container="app", section="requests", resource="cpu")
    with pytest.raises(plan.PlanError):
        plan.plan(change, deployment(), value)


def test_probe_selector_autoscaler_and_ingress() -> None:
    probe = SetProbePort(
        target=WEB, container="app", probe="readiness", handler="httpGet", was=8081, port=80
    )
    result = applied(deployment(), plan.plan(probe, deployment(), None).edits)
    assert app(result)["readinessProbe"]["httpGet"] == {"path": "/", "port": 80}

    meta = {"uid": "u1", "resourceVersion": "7"}
    service = {"metadata": meta, "spec": {"selector": {"app.kubernetes.io/name": "wbe"}}}
    selector = SetSelector(
        target=Target(kind="Service", namespace="shop", name="web"),
        key="app.kubernetes.io/name",
        was="wbe",
        value="web",
    )
    result = applied(service, plan.plan(selector, service, None).edits)
    assert result["spec"]["selector"] == {"app.kubernetes.io/name": "web"}

    hpa = {"metadata": meta, "spec": {"scaleTargetRef": {"kind": "Deployment", "name": "wbe"}}}
    scale = SetScaleTarget(
        target=Target(kind="HorizontalPodAutoscaler", namespace="shop", name="web"),
        was="wbe",
        value="web",
    )
    result = applied(hpa, plan.plan(scale, hpa, None).edits)
    assert result["spec"]["scaleTargetRef"] == {"kind": "Deployment", "name": "web"}

    path = {"path": "/", "backend": {"service": {"name": "wbe", "port": {"number": 80}}}}
    ingress = {"metadata": meta, "spec": {"rules": [{"http": {"paths": [path]}}]}}
    route = SetIngressBackend(
        target=Target(kind="Ingress", namespace="shop", name="web"),
        pointer="/spec/rules/0/http/paths/0/backend/service/name",
        was="wbe",
        value="web",
    )
    result = applied(ingress, plan.plan(route, ingress, None).edits)
    assert result["spec"]["rules"][0]["http"]["paths"][0]["backend"]["service"]["name"] == "web"
    bad = route.model_copy(update={"pointer": "/metadata/labels/app"})
    with pytest.raises(plan.PlanError):
        plan.plan(bad, ingress, None)


def test_a_field_that_changed_since_the_diagnosis_is_not_planned() -> None:
    obj = deployment()
    app(obj)  # a copy: change the real one below
    obj["spec"]["template"]["spec"]["containers"][1]["image"] = "reg.io:5000/team/web:3"
    change = SetImage(
        target=WEB, container="app", was="reg.io:5000/team/web:bad", image="reg.io:5000/team/web:2"
    )
    with pytest.raises(plan.PlanError) as stale:
        plan.plan(change, obj, None)
    assert stale.value.stale
    obj["spec"]["template"]["spec"]["containers"].pop()
    with pytest.raises(plan.PlanError) as gone:
        plan.plan(change, obj, None)
    assert gone.value.stale


def test_a_value_is_refused_when_none_was_asked_for() -> None:
    change = SetImage(
        target=WEB, container="app", was="reg.io:5000/team/web:bad", image="reg.io:5000/team/web:2"
    )
    with pytest.raises(plan.PlanError):
        plan.plan(change, deployment(), "3")


def test_the_review_masks_secrets_and_the_typed_value() -> None:
    change = SetEnv(target=WEB, container="app", name="DATABASE_URL")
    planned = plan.plan(change, deployment(), "s3cret-value")
    obj = applied(deployment(), planned.edits)
    obj["spec"]["template"]["spec"]["containers"][0]["env"] = [
        {"name": "DB_PASSWORD", "value": "correct horse"}
    ]
    text = live.show(obj, planned.edits, typed=True)
    assert live.TYPED in text and "LOG_LEVEL" in text
    for hidden in ("s3cret-value", "correct horse", "hunter2", "status", "resourceVersion"):
        assert hidden not in text


def test_who_manages_the_object() -> None:
    def tools(**meta: Any) -> list[str]:
        return [o.tool for o in live.managed_by({"metadata": meta})]

    assert tools() == []
    assert tools(annotations={"meta.helm.sh/release-name": "shop"}) == ["Helm"]
    assert tools(labels={"app.kubernetes.io/managed-by": "Helm"}) == ["Helm"]
    assert tools(annotations={"argocd.argoproj.io/tracking-id": "shop:apps/D:a/b"}) == ["Argo CD"]
    assert tools(managedFields=[{"manager": "argocd-controller"}]) == ["Argo CD"]
    assert tools(labels={"kustomize.toolkit.fluxcd.io/name": "apps"}) == ["Flux"]
    # helm-controller is Flux: its reconcile matters, not the next manual upgrade.
    flux = {"annotations": {"meta.helm.sh/release-name": "x"}}
    assert tools(managedFields=[{"manager": "helm-controller"}], **flux) == ["Flux"]
    owner = {"kind": "Prometheus", "name": "k8s", "controller": True}
    assert tools(ownerReferences=[owner]) == ["Prometheus"]


def finding(**extra: Any) -> Finding:
    return Finding(
        detector="oom",
        type="OOMKilled",
        severity=Severity.CRITICAL,
        resource="Pod/shop/web-1",
        workload="Deployment/shop/web",
        summary="killed",
        cause="too low",
        certainty=Certainty.MEDIUM,
        commands=[
            "kubectl set resources deployment/web -c app --limits=memory=256Mi -n shop",
            "kubectl describe pod web-1 -n shop",
        ],
        change=SetResource(
            target=WEB,
            container="app",
            section="limits",
            resource="memory",
            was="64Mi",
            value="256Mi",
        ),
        **extra,
    )


def test_a_model_cannot_offer_or_change_a_fix() -> None:
    bundle = EvidenceBundle(scope=Scope(cluster_id="c"), collected_at=datetime.now(UTC))
    incident = correlate([finding()])[0]
    ruled = from_rules(incident, bundle)
    assert ruled.change is not None and ruled.problem == "OOMKilled"

    def answered(commands: list[str]) -> Any:
        answer = AgentAnswer.model_validate(
            {
                "root_cause": "x",
                "explanation": "y",
                "confidence": 90,
                "commands": commands,
                "change": {"type": "image", "target": WEB, "container": "app", "was": "a"},
            }
        )
        return from_agent(incident, bundle, answer, []).change

    # The model's own command is only a command; the rules' fix goes away with its command.
    assert answered(["kubectl set image deployment/web app=evil -n shop"]) is None
    assert answered([]) == incident.root.change
