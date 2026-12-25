"""AKS through the machine's managed identity, against a fake Azure."""

import shlex
from pathlib import Path
from typing import Any

import pytest
from kubernetes.client.exceptions import ApiException
from pydantic import ValidationError
from urllib3.exceptions import MaxRetryError, NameResolutionError, SSLError

from kubeiq.clusters.aks import LEGACY_ENTRA, NO_ENTRA, AksScope, AksSource
from kubeiq.clusters.azure import (
    AKS_SERVER,
    MANY_IDENTITIES,
    NO_IDENTITY,
    NO_VM_IDENTITY,
    Azure,
)
from kubeiq.clusters.base import ConnectionMethod
from kubeiq.clusters.errors import CloudError
from tests.fake_clouds import (
    CA,
    CLIENT,
    PRINCIPAL,
    SUBSCRIPTION,
    TENANT,
    Clock,
    FakeAzure,
    aks_cluster,
    reply,
    user_config,
)

SCOPE = AksScope(subscription_id=SUBSCRIPTION)
SHOP = f"aks:{SUBSCRIPTION}/shop-rg/shop"
RESOURCE = (
    f"/subscriptions/{SUBSCRIPTION}/resourceGroups/Shop-RG"
    "/providers/Microsoft.ContainerService/managedClusters/shop"
)


class Setup:
    def __init__(self, env: dict[str, str] | None = None) -> None:
        self.clock = Clock()
        self.cloud = FakeAzure(self.clock)
        self.azure = Azure(self.cloud, env or {}, self.clock)
        self.source = AksSource(self.azure)

    def discover(self, *clusters: dict[str, Any]) -> None:
        self.cloud.clusters = list(clusters)
        self.source.set_scopes([SCOPE])
        self.source.discover()

    def state(self) -> Any:
        return self.source.status(SCOPE)


def bearer(setup: Setup, cluster_id: str = SHOP) -> str:
    config = setup.source.api_client(cluster_id).configuration
    value: str = config.get_api_key_with_prefix("authorization")
    return value


def test_finds_the_clusters_of_a_subscription_over_several_pages() -> None:
    s = Setup()
    s.cloud.page_size = 2
    s.discover(*(aks_cluster(n) for n in ("a", "b", "c", "d", "shop")))
    clusters = s.source.list_clusters()
    assert [c.name for c in clusters] == ["a", "b", "c", "d", "shop"]
    assert clusters[-1].id == SHOP
    assert clusters[-1].method == ConnectionMethod.AKS
    assert clusters[-1].server == "https://shop-dns-1a2b.hcp.westeurope.azmk8s.io"
    assert s.state().clusters == 5
    assert {c.host for c in s.cloud.calls} == {"management.azure.com"}


def test_signs_in_to_the_cluster_with_a_token_for_aks_and_checks_its_ca() -> None:
    s = Setup()
    s.discover(aks_cluster("shop"))
    token = bearer(s)
    assert token.startswith("Bearer ey")
    asked = [c.query["resource"] for c in s.cloud.meta if "resource" in c.query]
    assert asked == ["https://management.azure.com", AKS_SERVER]
    config = s.source.api_client(SHOP).configuration
    assert config.verify_ssl
    assert Path(config.ssl_ca_cert).read_bytes() == CA


def test_tokens_are_reused_then_renewed_before_they_end() -> None:
    s = Setup()
    s.cloud.lifetime = s.cloud.lifetime / 24  # an hour
    s.discover(aks_cluster("shop"))
    first = bearer(s)
    s.clock.forward(minutes=54)
    assert bearer(s) == first
    s.clock.forward(minutes=2)
    assert bearer(s) != first


def test_a_short_metadata_failure_keeps_a_valid_token() -> None:
    s = Setup()
    s.cloud.lifetime = s.cloud.lifetime / 24
    s.discover(aks_cluster("shop"))
    first = bearer(s)
    s.clock.forward(minutes=57)
    s.cloud.metadata_here = False
    assert bearer(s) == first
    s.clock.forward(minutes=3)
    with pytest.raises(CloudError):
        bearer(s)


def test_the_id_does_not_change_with_azures_spelling() -> None:
    s = Setup()
    s.discover(aks_cluster("shop", group="SHOP-rg"))
    assert s.source.list_clusters()[0].id == SHOP


def test_a_private_cluster_uses_its_private_name() -> None:
    s = Setup()
    s.discover(
        aks_cluster(
            "shop",
            privateFQDN="shop.abc.privatelink.westeurope.azmk8s.io",
            apiServerAccessProfile={"enablePrivateCluster": True},
        )
    )
    assert s.source.list_clusters()[0].server == "https://shop.abc.privatelink.westeurope.azmk8s.io"
    gone = MaxRetryError(None, "/", NameResolutionError("x", None, OSError()))  # type: ignore[arg-type]
    status = s.source.explain(SHOP, gone)
    assert "private" in ((status.error if status else None) or "")


# Clusters that cannot work this way


@pytest.mark.parametrize(
    ("over", "reason"),
    [
        ({"aadProfile": None}, NO_ENTRA),
        ({"aadProfile": {"serverAppID": CLIENT, "clientAppID": CLIENT}}, LEGACY_ENTRA),
        ({"powerState": {"code": "Stopped"}}, "It is stopped"),
        ({"fqdn": None}, "It is still being created"),
        ({"fqdn": "evil.example/path"}, "cannot use"),
    ],
)
def test_says_per_cluster_why_it_cannot_connect(over: dict[str, Any], reason: str) -> None:
    s = Setup()
    s.discover(aks_cluster("odd", **over), aks_cluster("shop"))
    assert [c.name for c in s.source.list_clusters()] == ["shop"]
    (skipped,) = s.state().skipped
    assert (skipped.name, skipped.location) == ("odd", "westeurope")
    assert reason in skipped.reason


def test_never_asks_for_the_credentials_of_a_cluster_without_entra() -> None:
    """For such a cluster Azure answers with the certificate of a local administrator."""
    s = Setup()
    s.discover(aks_cluster("odd", aadProfile=None))
    assert [c for c in s.cloud.calls if c.method == "POST"] == []


def test_never_calls_the_admin_credentials_api() -> None:
    s = Setup()
    s.discover(aks_cluster("shop"))
    assert not any("admin" in c.path.lower() for c in s.cloud.calls)


def test_keeps_only_the_ca_of_the_file_azure_returns() -> None:
    s = Setup()
    s.discover(aks_cluster("shop"))
    kept = f"{s.source._cas} {s.source._clusters}"
    assert "kubelogin" not in kept
    assert "users" not in kept


def test_reads_the_ca_a_few_times_a_day_and_after_a_certificate_failure() -> None:
    s = Setup()
    s.discover(aks_cluster("shop"))

    def asked() -> int:
        return sum(c.method == "POST" for c in s.cloud.calls)

    s.source.discover()
    assert asked() == 1
    s.source.explain(SHOP, MaxRetryError(None, "/", SSLError("bad")))  # type: ignore[arg-type]
    s.source.discover()
    assert asked() == 2
    s.clock.forward(hours=7)
    s.source.discover()
    assert asked() == 3


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"kubeconfigs": []},
        {"kubeconfigs": [{"value": "!!"}]},
        {"kubeconfigs": [{"value": user_config("bm90IGEgY2VydA==")}]},
    ],
)
def test_without_a_usable_ca_there_is_no_connection(body: dict[str, Any]) -> None:
    s = Setup()
    serve = s.cloud.serve
    s.cloud.answer["management.azure.com"] = lambda c: (
        reply(200, body) if c.method == "POST" else serve(c)
    )
    s.discover(aks_cluster("shop"))
    assert s.source.list_clusters() == []
    assert "certificate authority" in s.state().skipped[0].reason


# Identity


def test_identity_names_the_principal() -> None:
    identity = Setup().source.identity()
    assert identity.principal_id == PRINCIPAL
    assert identity.client_id == CLIENT
    assert identity.name == "kubeiq-vm"
    assert identity.subscription_id == SUBSCRIPTION
    assert identity.error is None


def test_identity_off_azure() -> None:
    s = Setup()
    s.cloud.metadata_here = False
    assert s.source.identity().error == NO_IDENTITY


def test_identity_on_another_clouds_metadata_service() -> None:
    s = Setup()
    s.cloud.serve_metadata = lambda call: reply(404, "<html>")  # type: ignore[method-assign]
    assert s.source.identity().error == NO_IDENTITY


def test_a_vm_without_an_identity_gets_the_command_for_it() -> None:
    s = Setup()
    s.cloud.identity = "none"
    identity = s.source.identity()
    assert identity.error == NO_VM_IDENTITY
    assert identity.commands == [
        f"az vm identity assign --name kubeiq-vm --resource-group ops --subscription {SUBSCRIPTION}"
    ]


def test_a_machine_with_several_identities_needs_a_choice() -> None:
    s = Setup()
    s.cloud.identity = "many"
    assert s.source.identity().error == MANY_IDENTITIES
    s.cloud.clusters = [aks_cluster("shop")]
    found = s.source.find(AksScope(subscription_id=SUBSCRIPTION, client_id=CLIENT))
    assert found.clusters[0].client_id == CLIENT
    assert all(c.query.get("client_id") == CLIENT for c in s.cloud.meta[-1:])


def workload(tmp_path: Path, **over: str) -> dict[str, str]:
    file = tmp_path / "token"
    file.write_text("pod-jwt\n")
    return {
        "AZURE_FEDERATED_TOKEN_FILE": str(file),
        "AZURE_TENANT_ID": TENANT,
        "AZURE_CLIENT_ID": CLIENT,
    } | over


def test_workload_identity_exchanges_the_pods_token(tmp_path: Path) -> None:
    s = Setup(workload(tmp_path))
    s.discover(aks_cluster("shop"))
    bearer(s)
    exchanges = [c for c in s.cloud.calls if c.host == "login.microsoftonline.com"]
    assert [c.form["scope"] for c in exchanges] == [
        "https://management.azure.com/.default",
        f"{AKS_SERVER}/.default",
    ]
    assert exchanges[0].path == f"/{TENANT}/oauth2/v2.0/token"
    assert exchanges[0].form["client_assertion"] == "pod-jwt"
    assert "client_secret" not in exchanges[0].form
    assert s.cloud.meta == []


def test_workload_identity_errors_name_what_to_check(tmp_path: Path) -> None:
    s = Setup(workload(tmp_path))
    s.cloud.answer["login.microsoftonline.com"] = lambda _: reply(
        400, {"error": "invalid_client", "error_description": "AADSTS70021 pod-jwt"}
    )
    error = s.source.identity().error or ""
    assert "federated credential" in error
    assert "pod-jwt" not in error


def test_the_pods_token_only_goes_to_entra_id(tmp_path: Path) -> None:
    s = Setup(workload(tmp_path, AZURE_AUTHORITY_HOST="https://login.evil.example/"))
    assert "not a Microsoft Entra ID address" in (s.source.identity().error or "")
    assert s.cloud.calls == []


def test_government_and_china_use_their_own_hosts(tmp_path: Path) -> None:
    s = Setup()
    s.cloud.environment = "AzureUSGovernmentCloud"
    s.cloud.arm_host = "management.usgovcloudapi.net"
    s.discover(aks_cluster("shop"))
    assert s.state().clusters == 1

    pod = Setup(
        workload(tmp_path, AZURE_AUTHORITY_HOST="https://login.partner.microsoftonline.cn/")
    )
    pod.cloud.arm_host = "management.chinacloudapi.cn"
    pod.discover(aks_cluster("shop"))
    assert {c.host for c in pod.cloud.calls} == {
        "login.partner.microsoftonline.cn",
        "management.chinacloudapi.cn",
    }


# Access


def test_a_subscription_kubeiq_may_not_list_comes_with_the_smallest_role() -> None:
    s = Setup()
    s.cloud.denied = {"list"}
    with pytest.raises(CloudError) as caught:
        s.source.find(SCOPE)
    assert PRINCIPAL in str(caught.value)
    define, assign = (shlex.split(c) for c in caught.value.commands)
    assert '"Actions":["Microsoft.ContainerService/managedClusters/read"]' in define[-1]
    assert "listCluster" not in define[-1]
    assert assign[assign.index("--assignee-object-id") + 1] == PRINCIPAL
    assert assign[assign.index("--scope") + 1] == f"/subscriptions/{SUBSCRIPTION}"
    assert assign[assign.index("--role") + 1] == f"KubeiQ cluster list {SUBSCRIPTION}"


def test_a_cluster_kubeiq_may_not_open_needs_the_two_roles() -> None:
    s = Setup()
    s.cloud.denied = {"ca"}
    s.cloud.clusters = [aks_cluster("shop")]
    (blocked,) = s.source.find(SCOPE).blocked
    assert blocked.grant
    user, reader = (shlex.split(c) for c in s.source.grant(blocked.cluster, "https://k/c.sh"))
    assert user[user.index("--role") + 1] == "Azure Kubernetes Service Cluster User Role"
    assert reader[reader.index("--role") + 1] == "Azure Kubernetes Service RBAC Reader"
    assert user[-1] == reader[-1] == RESOURCE


def test_kubernetes_rbac_binds_the_read_only_role_instead() -> None:
    s = Setup()
    s.cloud.clusters = [aks_cluster("shop", aadProfile={"managed": True, "enableAzureRBAC": False})]
    (cluster,) = s.source.find(SCOPE).clusters
    commands = s.source.grant(cluster, "https://kubeiq.example/api/v1/connect.sh")
    assert not any("RBAC Reader" in c for c in commands)
    assert commands[1] == (
        f"az aks get-credentials --name shop --resource-group Shop-RG --subscription {SUBSCRIPTION}"
    )
    assert commands[2] == (
        f"curl -fsSL https://kubeiq.example/api/v1/connect.sh | sh -s -- --user {PRINCIPAL}"
    )


@pytest.mark.parametrize(
    ("status", "code", "expected"),
    [
        (401, "InvalidAuthenticationTokenTenant", "another Microsoft Entra tenant"),
        (404, "SubscriptionNotFound", "was not found"),
        (429, "TooManyRequests", "limiting requests"),
        (500, "InternalServerError", "error (500, InternalServerError)"),
    ],
)
def test_explains_the_resource_manager_errors(status: int, code: str, expected: str) -> None:
    s = Setup()
    s.cloud.answer["management.azure.com"] = lambda _: reply(
        status, {"error": {"code": code, "message": "x"}}
    )
    s.discover()
    assert expected in (s.state().error or "")


@pytest.mark.parametrize(
    "link",
    [
        "https://evil.example/next",
        "https://management.azure.com.evil.example/next",
        "https://management.azure.com@evil.example/next",
        "http://management.azure.com/next",
    ],
)
def test_the_token_never_follows_a_next_page_elsewhere(link: str) -> None:
    s = Setup()
    s.cloud.answer["management.azure.com"] = lambda _: reply(200, {"value": [], "nextLink": link})
    s.discover()
    assert "not its own" in (s.state().error or "")
    assert len(s.cloud.calls) == 1


def test_an_endless_list_ends() -> None:
    s = Setup()
    again = "https://management.azure.com/again"
    s.cloud.answer["management.azure.com"] = lambda _: reply(200, {"value": [], "nextLink": again})
    s.discover()
    assert len(s.cloud.calls) <= 500


@pytest.mark.parametrize(
    "resource",
    [
        "/subscriptions/other",
        RESOURCE.replace(SUBSCRIPTION, TENANT),
        RESOURCE + "/../x",
        RESOURCE.replace("Shop-RG", "a b;$(id)"),
        None,
    ],
)
def test_ids_that_are_not_clusters_are_left_out(resource: str | None) -> None:
    s = Setup()
    s.discover(aks_cluster("shop") | {"id": resource})
    assert s.source.list_clusters() == []


@pytest.mark.parametrize("value", ["x", f"{SUBSCRIPTION}/x", "", "../../secrets"])
def test_only_ids_are_subscriptions(value: str) -> None:
    with pytest.raises(ValidationError):
        AksScope(subscription_id=value)
    if value:
        with pytest.raises(ValidationError):
            AksScope(subscription_id=SUBSCRIPTION, client_id=value)


def test_a_refusal_names_the_missing_role() -> None:
    s = Setup()
    s.discover(aks_cluster("shop"))
    status = s.source.explain(SHOP, ApiException(status=403))
    assert status is not None
    assert status.can_read is False
    assert "RBAC Reader" in (status.error or "")


@pytest.mark.parametrize("token", ["", "a.b", "a.bm90anNvbg.c", 7, None])
def test_a_token_that_is_not_one_is_an_error(token: Any) -> None:
    s = Setup()
    serve = s.cloud.serve_metadata
    s.cloud.serve_metadata = lambda c: (  # type: ignore[method-assign]
        reply(200, {"access_token": token, "expires_on": "1798200000"})
        if c.path.endswith("/token")
        else serve(c)
    )
    assert s.source.identity().error == "Azure sent a token KubeiQ cannot use"
