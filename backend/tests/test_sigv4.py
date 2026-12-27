"""The SigV4 signer against AWS's published examples, then against botocore's signer."""

from datetime import UTC, datetime
from typing import Any

import pytest

from kubeiq.clusters.sigv4 import AwsCredentials, presigned_url, query_string, signed_headers

# The credentials and time of AWS's Signature Version 4 test suite.
SUITE = AwsCredentials("AKIDEXAMPLE", "wJalrXUtnFEMI/K7MDENG+bPxRfiCYEXAMPLEKEY")
SUITE_NOW = datetime(2015, 8, 30, 12, 36, tzinfo=UTC)
BASE = "https://example.amazonaws.com/"


def signature(headers: dict[str, str]) -> str:
    return headers["Authorization"].rsplit("Signature=", 1)[1]


@pytest.mark.parametrize(
    ("case", "method", "url", "headers", "body", "expected"),
    [
        (
            "get-vanilla",
            "GET",
            BASE,
            {},
            b"",
            "5fa00fa31553b73ebf1942676e86291e8372ff2a2260956d9b8aae1d763fbf31",
        ),
        (
            "get-vanilla-query-order-key-case",
            "GET",
            f"{BASE}?{query_string({'Param2': 'value2', 'Param1': 'value1'})}",
            {},
            b"",
            "b97d918cfa904a5beff61c982a1b6f458b799221646efd99d3219ec94cdf2500",
        ),
        (
            "post-vanilla",
            "POST",
            BASE,
            {},
            b"",
            "5da7c1a2acd57cee7505fc6676e4e544621c30862966e37dddb68e92efbe5d6b",
        ),
        (
            "post-x-www-form-urlencoded",
            "POST",
            BASE,
            {"Content-Type": "application/x-www-form-urlencoded"},
            b"Param1=value1",
            "ff11897932ad3f4e8b18135d722051e5ac45fc38421b1da7b9d196a0fe09473a",
        ),
    ],
)
def test_signs_the_published_suite(
    case: str, method: str, url: str, headers: dict[str, str], body: bytes, expected: str
) -> None:
    signed = signed_headers(
        SUITE,
        method=method,
        url=url,
        region="us-east-1",
        service="service",
        now=SUITE_NOW,
        headers=headers,
        body=body,
    )
    assert signature(signed) == expected, case


def test_signs_the_iam_documentation_example() -> None:
    signed = signed_headers(
        SUITE,
        method="GET",
        url="https://iam.amazonaws.com/?Action=ListUsers&Version=2010-05-08",
        region="us-east-1",
        service="iam",
        now=SUITE_NOW,
        headers={"Content-Type": "application/x-www-form-urlencoded; charset=utf-8"},
    )
    assert signed["Authorization"] == (
        "AWS4-HMAC-SHA256 Credential=AKIDEXAMPLE/20150830/us-east-1/iam/aws4_request, "
        "SignedHeaders=content-type;host;x-amz-date, "
        "Signature=5d672d79c15b13162d9279b0855cfba6789a8edb4c82c400e06b5924a6f2b5d7"
    )


def test_presigns_the_s3_documentation_example() -> None:
    url = presigned_url(
        AwsCredentials("AKIAIOSFODNN7EXAMPLE", "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY"),
        url="https://examplebucket.s3.amazonaws.com/test.txt",
        params={},
        region="us-east-1",
        service="s3",
        now=datetime(2013, 5, 24, tzinfo=UTC),
        expires=86400,
        payload_hash="UNSIGNED-PAYLOAD",
    )
    assert url == (
        "https://examplebucket.s3.amazonaws.com/test.txt?X-Amz-Algorithm=AWS4-HMAC-SHA256"
        "&X-Amz-Credential=AKIAIOSFODNN7EXAMPLE%2F20130524%2Fus-east-1%2Fs3%2Faws4_request"
        "&X-Amz-Date=20130524T000000Z&X-Amz-Expires=86400&X-Amz-SignedHeaders=host"
        "&X-Amz-Signature=aeeed9bbccd4d02ee5c0109b86d86835f995330da4c265957d157751f604d404"
    )


TEMPORARY = AwsCredentials("ASIAEXAMPLE", "secret/with+signs", "session/token+with=signs==")


def frozen_botocore(monkeypatch: pytest.MonkeyPatch) -> Any:
    """botocore comes with LiteLLM; the product does not use it, but it is a good second opinion."""
    auth = pytest.importorskip("botocore.auth")
    monkeypatch.setattr(
        auth, "get_current_datetime", lambda **_: SUITE_NOW.replace(tzinfo=None), raising=False
    )
    return auth


def test_agrees_with_botocore_on_a_session_and_an_awkward_query(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    auth = frozen_botocore(monkeypatch)
    from botocore.awsrequest import AWSRequest
    from botocore.credentials import Credentials

    query = query_string({"nextToken": "a+b/c=~ é", "maxResults": "100"})
    url = f"https://eks.eu-west-1.amazonaws.com/clusters?{query}"
    ours = signed_headers(
        TEMPORARY, method="GET", url=url, region="eu-west-1", service="eks", now=SUITE_NOW
    )
    request = AWSRequest(method="GET", url=url)
    auth.SigV4Auth(
        Credentials(TEMPORARY.access_key, TEMPORARY.secret_key, TEMPORARY.token), "eks", "eu-west-1"
    ).add_auth(request)
    assert request.headers["X-Amz-Date"] == ours["X-Amz-Date"], "botocore's clock is not frozen"
    assert request.headers["Authorization"] == ours["Authorization"]


def test_presigned_cluster_token_agrees_with_botocore(monkeypatch: pytest.MonkeyPatch) -> None:
    """The way `aws eks get-token` does it: SigV4QueryAuth with the cluster in a signed header."""
    auth = frozen_botocore(monkeypatch)
    from botocore.awsrequest import AWSRequest
    from botocore.credentials import Credentials

    ours = presigned_url(
        TEMPORARY,
        url="https://sts.eu-west-1.amazonaws.com/",
        params={"Action": "GetCallerIdentity", "Version": "2011-06-15"},
        region="eu-west-1",
        service="sts",
        now=SUITE_NOW,
        expires=60,
        headers={"x-k8s-aws-id": "prod"},
    )
    request = AWSRequest(
        method="GET",
        url="https://sts.eu-west-1.amazonaws.com/?Action=GetCallerIdentity&Version=2011-06-15",
        headers={"x-k8s-aws-id": "prod"},
    )
    auth.SigV4QueryAuth(
        Credentials(TEMPORARY.access_key, TEMPORARY.secret_key, TEMPORARY.token),
        "sts",
        "eu-west-1",
        expires=60,
    ).add_auth(request)

    def parts(url: str) -> set[str]:
        return {p for p in url.split("?", 1)[1].split("&") if not p.startswith("X-Amz-Signature")}

    assert parts(ours) == parts(request.url)
    assert "X-Amz-SignedHeaders=host%3Bx-k8s-aws-id" in ours
    assert ours.rsplit("X-Amz-Signature=", 1)[1] == request.url.rsplit("X-Amz-Signature=", 1)[1]


def test_secrets_are_not_in_the_representation() -> None:
    assert "secret/with" not in repr(TEMPORARY)
    assert "session/token" not in repr(TEMPORARY)
