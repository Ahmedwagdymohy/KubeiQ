"""The Helm chart (deploy/helm/kubeiq): its copies, its versions, and what it renders.

The first part needs no Helm and always runs. The rest renders the chart and is skipped where Helm
is not installed; `make check-chart` (deploy/helm/check.sh) runs it with the Helm it was given."""

import json
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

from kubeiq import __version__

REPO = Path(__file__).resolve().parents[2]
CHART = REPO / "deploy/helm/kubeiq"
HELM = os.environ.get("KUBEIQ_TEST_HELM") or shutil.which("helm") or ""
VARIANTS = sorted(p.name.removesuffix("-values.yaml") for p in (CHART / "ci").glob("*-values.yaml"))

needs_helm = pytest.mark.skipif(not HELM, reason="Helm is not installed")


def test_copies_match_their_sources() -> None:
    """A chart cannot read outside its folder; run `make sync-chart` after changing the sources."""
    assert (CHART / "files/Caddyfile").read_text() == (REPO / "deploy/Caddyfile").read_text()
    sources = {p.name: p.read_text() for p in (REPO / "deploy/rbac").glob("*.yaml")}
    copies = {p.name: p.read_text() for p in (CHART / "files/rbac").glob("*.yaml")}
    assert copies == sources


def test_versions_and_images_follow_the_app_and_compose() -> None:
    chart = yaml.safe_load((CHART / "Chart.yaml").read_text())
    assert chart["version"] == chart["appVersion"] == __version__
    images = yaml.safe_load((CHART / "values.yaml").read_text())["images"]
    compose = yaml.safe_load((REPO / "docker-compose.yml").read_text())["services"]
    assert images["tag"] == ""  # the app's version
    assert images["proxy"] == compose["proxy"]["image"]
    assert images["postgres"] == compose["postgres"]["image"]
    for part in ("backend", "frontend"):
        assert images[part] == compose[part]["image"].split(":")[0]


def test_every_value_is_in_the_schema() -> None:
    schema = json.loads((CHART / "values.schema.json").read_text())
    values = yaml.safe_load((CHART / "values.yaml").read_text())

    def walk(value: Any, spec: dict[str, Any], path: str) -> None:
        if not isinstance(value, dict) or "properties" not in spec:
            return
        for key, inner in value.items():
            assert key in spec["properties"], f"{path}{key} is missing in values.schema.json"
            walk(inner, spec["properties"][key], f"{path}{key}.")

    walk(values, schema, "")


def helm(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run([HELM, *args], capture_output=True, text=True, check=False)  # noqa: S603


def render(*args: str, release: str = "kubeiq", namespace: str = "kubeiq-system") -> str:
    done = helm("template", release, str(CHART), "--namespace", namespace, *args)
    assert done.returncode == 0, done.stderr
    return done.stdout


def variant(name: str) -> dict[str, dict[str, Any]]:
    """The objects of one way to install it, as ``Kind`` or, when several, ``Kind/name``."""
    return objects(render("-f", str(CHART / f"ci/{name}-values.yaml")))


def objects(text: str) -> dict[str, dict[str, Any]]:
    found: dict[str, dict[str, Any]] = {}
    for item in yaml.safe_load_all(text):
        if item:
            found[f"{item['kind']}/{item['metadata']['name']}"] = item
            found.setdefault(item["kind"], item)
    return found


def pod_of(found: dict[str, dict[str, Any]]) -> dict[str, Any]:
    pod: dict[str, Any] = found["StatefulSet"]["spec"]["template"]["spec"]
    return pod


def containers(pod: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {c["name"]: c for c in [*pod.get("initContainers", []), *pod["containers"]]}


def env_of(found: dict[str, dict[str, Any]]) -> dict[str, Any]:
    return {
        e["name"]: e.get("value", e.get("valueFrom"))
        for e in containers(pod_of(found))["backend"]["env"]
    }


@needs_helm
@pytest.mark.parametrize("name", VARIANTS)
def test_nothing_secret_or_random_is_rendered(name: str) -> None:
    """Rendering twice gives the same objects, so an upgrade, Argo CD or Flux cannot replace a key:
    KubeiQ makes the keys on its volume, and the chart never holds one."""
    values = str(CHART / f"ci/{name}-values.yaml")
    text = render("-f", values)
    assert text == render("-f", values) == render("-f", values, "--is-upgrade")
    assert "Secret" not in {o["kind"] for o in objects(text).values()}
    templates = "".join(p.read_text() for p in (CHART / "templates").iterdir())
    assert not re.search(r"\b(lookup|rand\w+|genPrivateKey|uuidv4|now)\b\s", templates)


@needs_helm
@pytest.mark.parametrize("name", VARIANTS)
def test_pods_pass_the_restricted_standard(name: str) -> None:
    pod = pod_of(variant(name))
    assert not {"hostNetwork", "hostPID", "hostIPC"} & pod.keys()
    assert pod["securityContext"]["runAsNonRoot"] is True
    assert pod["securityContext"]["seccompProfile"] == {"type": "RuntimeDefault"}
    assert all(
        v.keys() & {"configMap", "emptyDir", "projected", "persistentVolumeClaim"}
        for v in pod["volumes"]
    )
    for container in containers(pod).values():
        security = container["securityContext"]
        assert security.get("runAsUser", pod["securityContext"]["runAsUser"]) > 0
        assert security["allowPrivilegeEscalation"] is False
        assert security["readOnlyRootFilesystem"] is True
        assert security["capabilities"]["drop"] == ["ALL"]
        added = security["capabilities"].get("add", [])
        assert added == (["NET_BIND_SERVICE"] if container["name"] == "proxy" else [])
        assert container["resources"]["requests"] and container["resources"]["limits"]
        assert not any("hostPort" in p for p in container.get("ports", []))
        assert "livenessProbe" in container


@needs_helm
@pytest.mark.parametrize("name", VARIANTS)
def test_one_pod_and_only_the_api_holds_the_token(name: str) -> None:
    found = variant(name)
    assert found["StatefulSet"]["spec"]["replicas"] == 1
    pod = pod_of(found)
    assert pod["automountServiceAccountToken"] is False
    assert found["ServiceAccount"]["automountServiceAccountToken"] is False
    holders = [
        c["name"]
        for c in containers(pod).values()
        if any("serviceaccount" in m["mountPath"] for m in c["volumeMounts"])
    ]
    assert holders == ([] if name == "stateless" else ["backend"])
    sockets = [
        c["name"]
        for c in containers(pod).values()
        if any(m["name"] == "postgres-socket" for m in c["volumeMounts"])
    ]
    assert sockets in ([], ["postgres", "backend"])


def _rules(file: str) -> Any:
    docs = yaml.safe_load_all((REPO / "deploy/rbac" / file).read_text())
    return next(d["rules"] for d in docs if d["kind"] == "ClusterRole")


@needs_helm
def test_roles_are_the_ones_in_deploy_rbac() -> None:
    roles = {k: v for k, v in variant("default").items() if k.startswith("ClusterRole/")}
    assert [r["rules"] for r in roles.values()] == [_rules("kubeiq-readonly.yaml")]
    assert "secrets" not in {
        r for rule in _rules("kubeiq-readonly.yaml") for r in rule["resources"]
    }

    changed = variant("ingress")
    prefix = "ClusterRole/kubeiq-system-kubeiq-"
    assert changed[f"{prefix}readonly"]["rules"] == _rules("kubeiq-readonly.yaml")
    assert changed[f"{prefix}changes"]["rules"] == _rules("kubeiq-changes.yaml")
    binding = changed["ClusterRoleBinding/kubeiq-system-kubeiq-changes"]
    assert binding["subjects"] == [
        {"kind": "ServiceAccount", "name": "kubeiq-app", "namespace": "kubeiq-system"}
    ]
    assert not any(kind.startswith("ClusterRole") for kind in variant("stateless"))


@needs_helm
def test_two_installs_do_not_share_cluster_wide_names() -> None:
    names = [
        {k for k in objects(render(namespace=ns)) if k.startswith("ClusterRole")}
        for ns in ("team-a", "team-b")
    ]
    assert names[0] & names[1] == {"ClusterRole", "ClusterRoleBinding"}  # the kinds themselves


@needs_helm
def test_public_address_and_trusted_proxies() -> None:
    def config(found: dict[str, dict[str, Any]]) -> str:
        return str(found["ConfigMap"]["data"]["Caddyfile"])

    plain = variant("default")
    assert "KUBEIQ_APP_URL" not in env_of(plain)
    assert "trusted_proxies" not in config(plain)

    ingress = variant("ingress")
    assert env_of(ingress)["KUBEIQ_APP_URL"] == "https://kubeiq.example.com"
    assert "trusted_proxies static private_ranges 100.64.0.0/10" in config(ingress)
    assert ingress["Ingress"]["spec"]["tls"][0]["secretName"] == "kubeiq-tls"
    assert ingress["NetworkPolicy"]["spec"]["ingress"][0]["ports"] == [{"port": "http"}]

    gateway = variant("gateway")
    assert env_of(gateway)["KUBEIQ_APP_URL"] == "https://kubeiq.example.com"
    assert env_of(gateway)["KUBEIQ_LLM_DAILY_TOKENS"] == "500000"
    assert "trusted_proxies static private_ranges" in config(gateway)

    http = objects(render("--set", "ingress.enabled=true,ingress.host=kubeiq.local"))
    assert env_of(http)["KUBEIQ_APP_URL"] == "http://kubeiq.local"


@needs_helm
def test_own_database_and_keys() -> None:
    database = variant("external-database")
    assert set(containers(pod_of(database))) == {"backend", "frontend", "proxy"}
    assert env_of(database)["KUBEIQ_DATABASE_URL"] == {
        "secretKeyRef": {"name": "kubeiq-database", "key": "KUBEIQ_DATABASE_URL"}
    }
    claim = database["StatefulSet"]["spec"]["volumeClaimTemplates"][0]["spec"]
    assert claim["storageClassName"] == "fast"
    assert "KUBEIQ_SECRET_KEY" not in env_of(database)

    stateless = variant("stateless")
    assert "volumeClaimTemplates" not in stateless["StatefulSet"]["spec"]
    # Required, not optional: a missing Secret stops the pod instead of making a new key.
    assert env_of(stateless)["KUBEIQ_SECRET_KEY"] == {
        "secretKeyRef": {"name": "kubeiq-keys", "key": "KUBEIQ_SECRET_KEY"}
    }
    assert env_of(stateless)["KUBEIQ_MASTER_KEY"]["secretKeyRef"]["key"] == "master"


@needs_helm
@pytest.mark.parametrize(
    ("setting", "reason"),
    [
        ("replicas=2", "replicas"),
        ("persistence.enabled=false", "would lose its database and keys"),
        (
            "persistence.enabled=false,database.existingSecret=db",
            "would lose its database and keys",
        ),
        ("ingress.enabled=true", "ingress.host"),
        ("httpRoute.enabled=true", "httpRoute.parentRefs"),
        ("cluster.enabled=false,cluster.changes=true", "cluster.changes"),
        ("env.KUBEIQ_SECRET_KEY=plain", "env.KUBEIQ_SECRET_KEY"),
        ("url=kubeiq.example.com", "url"),
    ],
)
def test_settings_that_cannot_work_are_refused(setting: str, reason: str) -> None:
    done = helm("template", "kubeiq", str(CHART), "--set", setting)
    assert done.returncode != 0
    assert reason in done.stderr


@pytest.mark.parametrize(
    ("answer", "code", "deleted"),
    [("exit 1", 1, False), ("echo persistentvolumeclaim/data-kubeiq-0", 0, False), ("", 0, True)],
)
def test_removing_access_never_deletes_kubeiq_itself(
    tmp_path: Path, answer: str, code: int, deleted: bool
) -> None:
    """The namespace goes only when connect.sh knows that KubeiQ and its data are not in it."""
    log, kubectl = tmp_path / "log", tmp_path / "kubectl"
    kubectl.write_text(
        f'#!/bin/sh\necho "$@" >>"{log}"\n'
        f'case "$*" in *get-contexts*) echo test ;; *"get statefulsets"*) {answer or ":"} ;; esac\n'
    )
    kubectl.chmod(0o755)
    done = subprocess.run(  # noqa: S603
        ["/bin/sh", str(REPO / "deploy/connect.sh"), "--context", "test", "--remove"],
        capture_output=True,
        text=True,
        env={"PATH": f"{tmp_path}:/usr/bin:/bin"},
    )
    assert done.returncode == code, done.stderr
    assert ("delete namespace" in log.read_text()) is deleted


@needs_helm
def test_the_chart_tells_kubeiq_where_it_runs() -> None:
    env = env_of(variant("default"))
    assert env["KUBEIQ_POD_NAMESPACE"] == {"fieldRef": {"fieldPath": "metadata.namespace"}}
    assert env["KUBEIQ_POD_NAME"] == {"fieldRef": {"fieldPath": "metadata.name"}}
    assert env["KUBEIQ_POD_UID"] == {"fieldRef": {"fieldPath": "metadata.uid"}}


TRY = REPO / "deploy/helm/try.sh"
KUBECONFIG_TWO = """\
apiVersion: v1
kind: Config
current-context: remote
clusters:
- {name: far, cluster: {server: "https://34.1.2.3"}}
- {name: near, cluster: {server: "https://127.0.0.1:1"}}
contexts:
- {name: remote, context: {cluster: far, user: u}}
- {name: kind-x, context: {cluster: near, user: u}}
users:
- {name: u, user: {}}
"""


@pytest.mark.skipif(not shutil.which("kubectl"), reason="kubectl is not installed")
def test_the_try_script_installs_only_on_a_named_local_cluster(tmp_path: Path) -> None:
    kubeconfig = tmp_path / "kubeconfig"
    kubeconfig.write_text(KUBECONFIG_TWO)
    sh = shutil.which("sh") or "/bin/sh"

    def tried(*args: str) -> subprocess.CompletedProcess[str]:
        # A helm that records being called: nothing may reach it when the cluster is refused.
        env = {**os.environ, "HELM": str(tmp_path / "helm"), "KUBECONFIG": str(kubeconfig)}
        return subprocess.run(  # noqa: S603
            [sh, str(TRY), *args], capture_output=True, text=True, check=False, env=env
        )

    (tmp_path / "helm").write_text(f"#!/bin/sh\necho called >> {tmp_path}/called\nexit 1\n")
    (tmp_path / "helm").chmod(0o755)
    # Never the current context, even when KUBECONFIG names a file.
    nothing = tried()
    assert nothing.returncode == 2 and "never uses the current kubectl context" in nothing.stderr
    assert tried("--kubeconfig", str(kubeconfig)).returncode == 2
    remote = tried("--kubeconfig", str(kubeconfig), "--context", "remote")
    assert remote.returncode == 2 and "Refusing to install on 34.1.2.3" in remote.stderr
    unknown = tried("--kubeconfig", str(kubeconfig), "--context", "nope")
    assert unknown.returncode == 2 and "no context named nope" in unknown.stderr
    assert not (tmp_path / "called").exists()
    # A local one gets as far as helm, with the file and context spelled out.
    local = tried("--kubeconfig", str(kubeconfig), "--context", "kind-x")
    assert local.returncode != 2 and (tmp_path / "called").exists()
    script = TRY.read_text()
    assert '--kubeconfig "$kubeconfig" --kube-context "$context"' in script
    assert "unset KUBECONFIG" in script
