"""EKS through the machine's IAM role, against a fake AWS."""

import base64
import shlex
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest
from kubernetes.client.exceptions import ApiException
from pydantic import ValidationError
from urllib3.exceptions import ConnectTimeoutError, MaxRetryError

from kubeiq.clusters.aws import NO_IDENTITY, NO_ROLE, SILENT, Aws, role_arn_of
from kubeiq.clusters.base import ClusterNotFoundError, ConnectionMethod
from kubeiq.clusters.cloud import RESTRICTED
from kubeiq.clusters.eks import EksScope, EksSource
from kubeiq.clusters.errors import CloudError
from tests.fake_clouds import CA, Clock, FakeAws, eks_cluster, reply

ROLE = "arn:aws:iam::111122223333:role/kubeiq"
OTHER = "arn:aws:iam::444455556666:role/ops/read-eks"


class Setup:
    def __init__(self, env: dict[str, str] | None = None) -> None:
        self.clock = Clock()
        self.cloud = FakeAws(self.clock)
        self.aws = Aws(self.cloud, env or {}, self.clock)
        self.source = EksSource(self.aws)

    def discover(self, *scopes: EksScope) -> None:
        self.source.set_scopes(list(scopes) or [EksScope(region="us-east-1")])
        self.source.discover()


def bearer(setup: Setup, cluster_id: str) -> str:
    config = setup.source.api_client(cluster_id).configuration
    value: str = config.get_api_key_with_prefix("authorization")
    return value


def presigned(token: str) -> tuple[str, dict[str, str]]:
    raw = token.removeprefix("Bearer ").removeprefix("k8s-aws-v1.")
    url = urlsplit(base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4)).decode())
    return url.netloc, {k: v[0] for k, v in parse_qs(url.query).items()}


def test_finds_the_clusters_of_each_region_over_several_pages() -> None:
    s = Setup()
    s.cloud.page_size = 2
    s.cloud.clusters = {
        "us-east-1": [eks_cluster(n) for n in ("a", "b", "c", "d", "e")],
        "eu-west-1": [eks_cluster("shop", "eu-west-1")],
    }
    s.discover(EksScope(region="us-east-1"), EksScope(region="eu-west-1"))

    clusters = s.source.list_clusters()
    assert [c.id for c in clusters] == [
        "eks:111122223333/eu-west-1/shop",
        *(f"eks:111122223333/us-east-1/{n}" for n in "abcde"),
    ]
    assert clusters[0].method == ConnectionMethod.EKS
    assert clusters[0].server == "https://shop.gr7.eu-west-1.eks.amazonaws.com"
    assert [s.source.status(x).clusters for x in s.source.scopes] == [5, 1]
    hosts = {c.host for c in s.cloud.calls}
    assert hosts == {
        "eks.us-east-1.amazonaws.com",
        "eks.eu-west-1.amazonaws.com",
        "sts.us-east-1.amazonaws.com",
    }


def test_the_token_is_a_presigned_question_for_this_cluster_only() -> None:
    s = Setup()
    s.cloud.clusters = {"eu-west-1": [eks_cluster("shop", "eu-west-1")]}
    s.discover(EksScope(region="eu-west-1"))
    cluster_id = "eks:111122223333/eu-west-1/shop"

    token = bearer(s, cluster_id)
    assert token.startswith("Bearer k8s-aws-v1.")
    assert "=" not in token
    host, query = presigned(token)
    assert host == "sts.eu-west-1.amazonaws.com"
    assert query["Action"] == "GetCallerIdentity"
    assert query["X-Amz-SignedHeaders"] == "host;x-k8s-aws-id"
    assert query["X-Amz-Expires"] == "60"
    assert "very-secret" not in str(query)

    config = s.source.api_client(cluster_id).configuration
    assert config.verify_ssl
    assert Path(config.ssl_ca_cert).read_bytes() == CA


def test_tokens_are_reused_then_renewed_before_they_end() -> None:
    s = Setup()
    s.cloud.clusters = {"us-east-1": [eks_cluster("shop")]}
    s.discover()
    first = bearer(s, "eks:111122223333/us-east-1/shop")
    s.clock.forward(minutes=9)
    assert bearer(s, "eks:111122223333/us-east-1/shop") == first
    s.clock.forward(minutes=2)  # a cluster takes a token for 15 minutes
    assert bearer(s, "eks:111122223333/us-east-1/shop") != first
    assert s.cloud.issued == 1

    s.clock.forward(minutes=46)  # four minutes left of the hour: new credentials
    assert presigned(bearer(s, "eks:111122223333/us-east-1/shop"))[1][
        "X-Amz-Security-Token"
    ].startswith("session-2")


def test_a_token_never_outlives_its_credentials() -> None:
    s = Setup()
    s.cloud.lifetime = s.cloud.lifetime / 10  # six minutes
    s.cloud.clusters = {"us-east-1": [eks_cluster("shop")]}
    s.discover()
    first = bearer(s, "eks:111122223333/us-east-1/shop")
    s.clock.forward(minutes=5, seconds=1)
    assert bearer(s, "eks:111122223333/us-east-1/shop") != first


def test_a_short_metadata_failure_keeps_valid_credentials() -> None:
    s = Setup()
    s.aws.credentials()
    s.clock.forward(minutes=57)
    s.cloud.metadata_here = False
    assert s.aws.credentials().access_key == "ASIA1"
    s.clock.forward(minutes=2, seconds=30)
    with pytest.raises(CloudError, match="No AWS identity"):
        s.aws.credentials()


# Where the identity comes from


def test_the_instance_role_uses_metadata_version_2_only() -> None:
    s = Setup()
    s.source.identity()
    first, *rest = [(c.method, c.path) for c in s.cloud.meta]
    assert first == ("PUT", "/latest/api/token")
    assert all(c.headers.get("X-aws-ec2-metadata-token") for c in s.cloud.meta if c.method == "GET")
    assert rest


def test_refuses_a_machine_without_version_2() -> None:
    """A service that does not hand out a session token is not asked without one."""
    s = Setup()
    s.cloud.serve_metadata = lambda call: reply(403)  # type: ignore[method-assign]
    assert s.source.identity().error == NO_IDENTITY
    assert {c.method for c in s.cloud.meta} == {"PUT"}


def test_identity_names_the_role_and_account() -> None:
    identity = Setup().source.identity()
    assert identity.role_arn == ROLE
    assert identity.account == "111122223333"
    assert identity.region == "us-east-1"
    assert identity.error is None


def test_identity_off_aws() -> None:
    s = Setup()
    s.cloud.metadata_here = False
    identity = s.source.identity()
    assert identity.error == NO_IDENTITY
    assert identity.commands == []


def test_an_instance_without_a_role_gets_the_commands_for_it() -> None:
    s = Setup()
    s.cloud.role = None
    identity = s.source.identity()
    assert identity.error == NO_ROLE
    assert identity.commands[-1] == (
        "aws ec2 associate-iam-instance-profile --region us-east-1 "
        "--instance-id i-0abc1234def567890 --iam-instance-profile Name=kubeiq"
    )


def test_a_silent_metadata_service_means_one_hop_too_few() -> None:
    s = Setup()
    s.cloud.silent = True
    identity = s.source.identity()
    assert identity.error == SILENT
    assert "--http-put-response-hop-limit 2" in identity.commands[0]
    assert "<instance-id>" in identity.commands[0]


def test_irsa_exchanges_the_pods_token_without_signing(tmp_path: Path) -> None:
    file = tmp_path / "token"
    file.write_text("pod-jwt\n")
    s = Setup(
        {"AWS_WEB_IDENTITY_TOKEN_FILE": str(file), "AWS_ROLE_ARN": OTHER, "AWS_REGION": "eu-west-1"}
    )
    identity = s.source.identity()
    exchange = s.cloud.calls[0]
    assert exchange.host == "sts.eu-west-1.amazonaws.com"
    assert exchange.form["Action"] == "AssumeRoleWithWebIdentity"
    assert exchange.form["WebIdentityToken"] == "pod-jwt"
    assert "Authorization" not in exchange.headers
    assert identity.role_arn == OTHER  # in full, with its path
    assert s.cloud.meta == []


def test_irsa_that_is_not_trusted_says_what_to_check(tmp_path: Path) -> None:
    file = tmp_path / "token"
    file.write_text("pod-jwt")
    s = Setup({"AWS_WEB_IDENTITY_TOKEN_FILE": str(file), "AWS_ROLE_ARN": OTHER})
    s.cloud.denied = {"assume"}
    error = s.source.identity().error or ""
    assert "trust policy" in error
    assert "pod-jwt" not in error


@pytest.mark.parametrize(
    ("env", "url"),
    [
        (
            {"AWS_CONTAINER_CREDENTIALS_RELATIVE_URI": "/v2/credentials/abc"},
            "http://169.254.170.2/v2/credentials/abc",
        ),
        (
            {"AWS_CONTAINER_CREDENTIALS_FULL_URI": "http://169.254.170.23/v1/credentials"},
            "http://169.254.170.23/v1/credentials",
        ),
        (
            {"AWS_CONTAINER_CREDENTIALS_FULL_URI": "http://[fd00:ec2::23]/v1/credentials"},
            "http://[fd00:ec2::23]/v1/credentials",
        ),
    ],
)
def test_task_roles_and_pod_identity(tmp_path: Path, env: dict[str, str], url: str) -> None:
    file = tmp_path / "token"
    file.write_text("pod-token")
    s = Setup(
        env | {"AWS_CONTAINER_AUTHORIZATION_TOKEN_FILE": str(file), "AWS_REGION": "us-east-1"}
    )
    assert s.source.identity().role_arn == ROLE
    assert s.cloud.meta[0].url == url
    assert s.cloud.meta[0].headers == {"Authorization": "pod-token"}


@pytest.mark.parametrize(
    "env",
    [
        {"AWS_CONTAINER_CREDENTIALS_FULL_URI": "http://evil.example/v1"},
        {"AWS_CONTAINER_CREDENTIALS_FULL_URI": "https://169.254.170.23@evil.example/"},
        {"AWS_CONTAINER_CREDENTIALS_FULL_URI": "http://169.254.170.23.evil.example/"},
        {"AWS_CONTAINER_CREDENTIALS_RELATIVE_URI": "@evil.example/"},
    ],
)
def test_container_credentials_only_come_from_awss_addresses(env: dict[str, str]) -> None:
    s = Setup(env | {"AWS_CONTAINER_AUTHORIZATION_TOKEN": "pod-token"})
    assert s.source.identity().error
    assert s.cloud.meta == [] or all(c.host == "169.254.169.254" for c in s.cloud.meta)


def test_long_lived_keys_in_the_environment_are_not_used() -> None:
    """They are there for something else, such as a model on Bedrock."""
    s = Setup({"AWS_ACCESS_KEY_ID": "AKIAKEY", "AWS_SECRET_ACCESS_KEY": "long-lived"})
    s.cloud.metadata_here = False
    assert s.source.identity().error == NO_IDENTITY


# Another account


def test_assumes_the_role_an_admin_names() -> None:
    s = Setup()
    s.cloud.clusters = {"us-east-1": [eks_cluster("theirs")]}
    scope = EksScope(region="us-east-1", role_arn=OTHER)
    s.discover(scope)
    assert [c.id for c in s.source.list_clusters()] == ["eks:444455556666/us-east-1/theirs"]
    assume = next(c for c in s.cloud.calls if c.form.get("Action") == "AssumeRole")
    assert assume.form["RoleArn"] == OTHER
    assert "Authorization" in assume.headers
    _, query = presigned(bearer(s, "eks:444455556666/us-east-1/theirs"))
    assert query["X-Amz-Credential"].startswith("ASIA2/")
    commands = s.source.grant(s.source.find(scope).clusters[0], "https://k/connect.sh")
    assert f"--principal-arn {OTHER}" in commands[0]


def test_a_role_that_may_not_be_assumed_comes_with_its_commands() -> None:
    s = Setup()
    s.cloud.denied = {"assume"}
    with pytest.raises(CloudError) as caught:
        s.source.find(EksScope(region="us-east-1", role_arn=OTHER))
    assert f"{ROLE} may not assume {OTHER}" in str(caught.value)
    create, allow = (shlex.split(c) for c in caught.value.commands)
    assert create[:5] == ["aws", "iam", "create-role", "--role-name", "read-eks"]
    assert f'"AWS":"{ROLE}"' in create[-1]
    assert allow[4] == "kubeiq"
    assert f'"Resource":"{OTHER}"' in allow[-1]


def test_the_same_cluster_through_two_roles_is_one_cluster() -> None:
    s = Setup()
    s.cloud.clusters = {"us-east-1": [eks_cluster("shop")]}
    same_account = "arn:aws:iam::111122223333:role/second"
    s.discover(EksScope(region="us-east-1"), EksScope(region="us-east-1", role_arn=same_account))
    assert len(s.source.list_clusters()) == 1
    assert [s.source.status(x).clusters for x in s.source.scopes] == [1, 0]


# What goes wrong


def test_no_permission_to_list_names_the_role_and_the_policy() -> None:
    s = Setup()
    s.cloud.denied = {"list"}
    with pytest.raises(CloudError) as caught:
        s.source.find(EksScope(region="us-east-1"))
    assert str(caught.value).startswith(f"{ROLE} may not list EKS clusters")
    words = shlex.split(caught.value.commands[0])
    assert words[:5] == ["aws", "iam", "put-role-policy", "--role-name", "kubeiq"]
    assert '"Action":["eks:ListClusters","eks:DescribeCluster"]' in words[-1]


@pytest.mark.parametrize(
    ("status", "code", "expected"),
    [
        (403, "InvalidSignatureException", "clock"),
        (403, "UnrecognizedClientException", "turned on in the account"),
        (429, "ThrottlingException", "limiting requests"),
        (500, "ServerException", "Amazon EKS error (500, ServerException)"),
    ],
)
def test_explains_the_eks_api_errors(status: int, code: str, expected: str) -> None:
    s = Setup()
    s.cloud.answer["eks.us-east-1.amazonaws.com"] = lambda _: reply(
        status, {"message": "x"}, **{"x-amzn-ErrorType": f"{code}:http://internal/"}
    )
    s.discover()
    assert expected in (s.source.status(s.source.scopes[0]).error or "")


def test_a_failing_api_keeps_the_clusters_already_known() -> None:
    s = Setup()
    s.cloud.clusters = {"us-east-1": [eks_cluster("shop"), eks_cluster("jobs")]}
    s.discover()
    client = s.source.api_client("eks:111122223333/us-east-1/shop")
    s.cloud.denied = {"list"}
    s.source.discover()
    assert len(s.source.list_clusters()) == 2
    assert s.source.status(s.source.scopes[0]).error

    s.cloud.denied = {"describe"}  # one call later: the list works, the details do not
    s.source.discover()
    assert len(s.source.list_clusters()) == 2
    assert s.source.status(s.source.scopes[0]).error is None

    s.cloud.denied = set()
    s.cloud.clusters["us-east-1"].pop()  # deleted in AWS
    s.source.discover()
    assert [c.name for c in s.source.list_clusters()] == ["shop"]
    assert s.source.api_client("eks:111122223333/us-east-1/shop") is client  # nothing changed


def test_removing_a_region_removes_its_clusters() -> None:
    s = Setup()
    s.cloud.clusters = {"us-east-1": [eks_cluster("shop")]}
    s.discover()
    s.source.set_scopes([])
    assert s.source.list_clusters() == []
    with pytest.raises(ClusterNotFoundError):
        s.source.api_client("eks:111122223333/us-east-1/shop")


@pytest.mark.parametrize(
    ("over", "reason"),
    [
        ({"status": "CREATING", "endpoint": None, "certificateAuthority": {}}, "being created"),
        ({"certificateAuthority": {"data": "bm90IGEgY2VydA=="}}, "certificate authority"),
        ({"certificateAuthority": {"data": "***"}}, "certificate authority"),
        ({"endpoint": "http://plain.example"}, "cannot use"),
        ({"endpoint": "https://user@evil.example"}, "cannot use"),
        ({"endpoint": "https://a.example/path?x=1"}, "cannot use"),
    ],
)
def test_a_cluster_that_cannot_be_used_is_listed_with_its_reason(
    over: dict[str, Any], reason: str
) -> None:
    s = Setup()
    s.cloud.clusters = {"us-east-1": [eks_cluster("odd", **over), eks_cluster("shop")]}
    s.discover()
    assert [c.name for c in s.source.list_clusters()] == ["shop"]
    (skipped,) = s.source.status(s.source.scopes[0]).skipped
    assert skipped.name == "odd"
    assert reason in skipped.reason


def test_names_from_aws_that_are_not_names_never_reach_a_url() -> None:
    s = Setup()
    s.cloud.answer["eks.us-east-1.amazonaws.com"] = lambda call: (
        reply(200, {"clusters": ["../../x", "a b", "$(id)", "-x"]})
        if call.path == "/clusters"
        else pytest.fail(call.url)
    )
    s.discover()
    assert s.source.list_clusters() == []


def test_an_answer_that_makes_no_sense_is_an_error_not_a_crash() -> None:
    s = Setup()
    s.cloud.answer["eks.us-east-1.amazonaws.com"] = lambda _: reply(200, {"clusters": 7})
    s.discover()
    assert "does not understand" in (s.source.status(s.source.scopes[0]).error or "")


@pytest.mark.parametrize(
    "body",
    ["", "<x", "<!DOCTYPE a [<!ENTITY b 'c'>]><a>&b;</a>", "<a><Account>12</Account></a>"],
)
def test_a_bad_sts_answer_is_an_error_not_a_crash(body: str) -> None:
    s = Setup()
    s.cloud.answer["sts.us-east-1.amazonaws.com"] = lambda _: reply(200, body)
    assert s.source.identity().error


@pytest.mark.parametrize(
    "region",
    ["us-east-1.evil.example", "us-east-1/", "", "us-iso-east-1", "US-EAST-1", "us-east-1\n", "x"],
)
def test_only_regions_are_regions(region: str) -> None:
    with pytest.raises(ValidationError):
        EksScope(region=region)
    with pytest.raises(CloudError):
        Setup().aws.eks(region, "/clusters", {})


@pytest.mark.parametrize(
    "role",
    [
        "kubeiq",
        "arn:aws:iam::1:role/x",
        "arn:aws:iam::111122223333:user/x",
        "arn:aws:iam::111122223333:role/x y",
        "arn:aws:iam::111122223333:role/$(id)",
        "arn:aws:iam::111122223333:role/x\n",
    ],
)
def test_only_role_arns_are_roles(role: str) -> None:
    if role.strip() != role:  # surrounding space is tidied, not refused
        assert EksScope(region="us-east-1", role_arn=role).role_arn == role.strip()
        return
    with pytest.raises(ValidationError):
        EksScope(region="us-east-1", role_arn=role)


def test_blank_role_is_the_machines_own() -> None:
    assert EksScope(region="us-east-1", role_arn=" ").role_arn is None


@pytest.mark.parametrize(
    ("region", "host"),
    [
        ("cn-north-1", "eks.cn-north-1.amazonaws.com.cn"),
        ("us-gov-west-1", "eks.us-gov-west-1.amazonaws.com"),
        ("eusc-de-east-1", "eks.eusc-de-east-1.amazonaws.eu"),
    ],
)
def test_each_partition_has_its_own_hosts(region: str, host: str) -> None:
    s = Setup()
    s.cloud.clusters = {region: []}
    s.aws.eks(region, "/clusters", {})
    assert s.cloud.calls[-1].host == host


# Access


def cluster_of(setup: Setup, **over: Any) -> Any:
    setup.cloud.clusters = {"us-east-1": [eks_cluster("shop", **over)]}
    return setup.source.find(EksScope(region="us-east-1")).clusters[0]


def test_grants_an_access_entry_with_the_view_policy() -> None:
    s = Setup()
    assert s.source.grant(cluster_of(s), "https://k/connect.sh") == [
        "aws eks create-access-entry --cluster-name shop --region us-east-1 "
        f"--principal-arn {ROLE}",
        "aws eks associate-access-policy --cluster-name shop --region us-east-1 "
        f"--principal-arn {ROLE} "
        "--policy-arn arn:aws:eks::aws:cluster-access-policy/AmazonEKSViewPolicy "
        "--access-scope type=cluster",
    ]


def test_a_cluster_without_access_entries_turns_them_on_first() -> None:
    s = Setup()
    cluster = cluster_of(s, accessConfig={"authenticationMode": "CONFIG_MAP"})
    commands = s.source.grant(cluster, "https://k/connect.sh")
    assert commands[0].endswith("--access-config authenticationMode=API_AND_CONFIG_MAP")
    assert len(commands) == 3


@pytest.mark.parametrize("status", [401, 403])
def test_a_refusal_means_no_access_entry(status: int) -> None:
    s = Setup()
    s.cloud.clusters = {"us-east-1": [eks_cluster("shop")]}
    s.discover()
    result = s.source.explain("eks:111122223333/us-east-1/shop", ApiException(status=status))
    assert result is not None
    assert result.reachable
    assert result.can_read is False
    assert "access entry" in (result.error or "")


def test_an_unreachable_private_cluster_says_so() -> None:
    s = Setup()
    timeout = MaxRetryError(None, "/version", ConnectTimeoutError("timed out"))  # type: ignore[arg-type]
    private = cluster_of(s, resourcesVpcConfig={"endpointPublicAccess": False})
    assert "private" in (s.source.explain_for(private, timeout).error or "")  # type: ignore[union-attr]
    office = {"endpointPublicAccess": True, "publicAccessCidrs": ["198.51.100.0/24"]}
    limited = cluster_of(s, resourcesVpcConfig=office)
    assert s.source.explain_for(limited, timeout).error == RESTRICTED  # type: ignore[union-attr]
    assert s.source.explain_for(cluster_of(s), timeout) is None  # the usual description


def test_role_behind_a_session() -> None:
    assert role_arn_of("arn:aws-cn:sts::111122223333:assumed-role/kubeiq/i-0") == (
        "arn:aws-cn:iam::111122223333:role/kubeiq"
    )
