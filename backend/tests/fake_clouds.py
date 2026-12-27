"""AWS and Azure as KubeiQ sees them, from their documented APIs. No request leaves the test."""

import base64
import json
from collections.abc import Callable, Mapping
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import parse_qs, urlsplit

import yaml
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from kubeiq.clusters.cloud import Http, MetadataSilentError, Reply

START = datetime(2026, 12, 25, 12, 0, tzinfo=UTC)


def make_ca() -> bytes:
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "fake cluster CA")])
    return (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(1)
        .not_valid_before(START - timedelta(days=1))
        .not_valid_after(START + timedelta(days=3650))
        .sign(key, hashes.SHA256())
        .public_bytes(serialization.Encoding.PEM)
    )


CA = make_ca()
CA_DATA = base64.b64encode(CA).decode()


class Clock:
    def __init__(self) -> None:
        self.time = START

    def __call__(self) -> datetime:
        return self.time

    def forward(self, **delta: float) -> None:
        self.time += timedelta(**delta)


class Call:
    def __init__(self, method: str, url: str, headers: Mapping[str, str], body: bytes) -> None:
        self.method, self.url, self.headers = method, url, dict(headers)
        self.host = urlsplit(url).hostname or ""
        self.path = urlsplit(url).path
        self.query = {k: v[0] for k, v in parse_qs(urlsplit(url).query).items()}
        self.form = {k: v[0] for k, v in parse_qs(body.decode()).items()}


def reply(status: int, body: Any = "", **headers: str) -> Reply:
    text = body if isinstance(body, str) else json.dumps(body)
    return Reply(status, text.encode(), headers)


class FakeHttp(Http):
    """Records every request; ``answer`` holds one-off replies by host."""

    def __init__(self) -> None:
        self.calls: list[Call] = []
        self.meta: list[Call] = []
        self.answer: dict[str, Callable[[Call], Reply]] = {}
        self.silent = False  # the metadata service takes requests and never answers
        self.metadata_here = True

    def api(
        self, method: str, url: str, headers: Mapping[str, str], body: bytes | None = None
    ) -> Reply:
        assert url.startswith("https://")
        call = Call(method, url, headers, body or b"")
        self.calls.append(call)
        if call.host in self.answer:
            return self.answer[call.host](call)
        return self.serve(call)

    def metadata(self, method: str, url: str, headers: Mapping[str, str]) -> Reply | None:
        assert url.startswith("http://169.254.") or url.startswith("http://[fd00:ec2::23]")
        call = Call(method, url, headers, b"")
        self.meta.append(call)
        if self.silent:
            raise MetadataSilentError
        return self.serve_metadata(call) if self.metadata_here else None

    def serve(self, call: Call) -> Reply:
        raise NotImplementedError

    def serve_metadata(self, call: Call) -> Reply | None:
        raise NotImplementedError


def eks_cluster(name: str, region: str = "us-east-1", **over: Any) -> dict[str, Any]:
    return {
        "name": name,
        "arn": f"arn:aws:eks:{region}:111122223333:cluster/{name}",
        "status": "ACTIVE",
        "endpoint": f"https://{name.upper()}.gr7.{region}.eks.amazonaws.com",
        "certificateAuthority": {"data": CA_DATA},
        "resourcesVpcConfig": {
            "endpointPublicAccess": True,
            "publicAccessCidrs": ["0.0.0.0/0"],
        },
        "accessConfig": {"authenticationMode": "API"},
    } | over


class FakeAws(FakeHttp):
    """An account with EKS clusters, an EC2 instance with a role, and STS."""

    def __init__(self, clock: Clock) -> None:
        super().__init__()
        self.clock = clock
        self.role: str | None = "kubeiq"
        self.clusters: dict[str, list[dict[str, Any]]] = {}  # by region
        self.page_size = 100
        self.denied: set[str] = set()  # "list", "describe", "assume"
        self.lifetime = timedelta(hours=1)
        self.issued = 0

    def credentials(self) -> dict[str, str]:
        self.issued += 1
        return {
            "AccessKeyId": f"ASIA{self.issued}",
            "SecretAccessKey": f"very-secret-{self.issued}",
            "Token": f"session-{self.issued}",
            "Expiration": (self.clock() + self.lifetime).strftime("%Y-%m-%dT%H:%M:%SZ"),
        }

    def serve_metadata(self, call: Call) -> Reply | None:
        if call.host != "169.254.169.254":  # ECS and EKS Pod Identity
            return reply(200, self.credentials())
        if call.path == "/latest/api/token":
            assert call.method == "PUT"
            return reply(200, "imds-session")
        # Version 2 only: a request without the session token is refused.
        if call.headers.get("X-aws-ec2-metadata-token") != "imds-session":
            return reply(401)
        if call.path == "/latest/dynamic/instance-identity/document":
            return reply(200, {"instanceId": "i-0abc1234def567890", "region": "us-east-1"})
        roles = "/latest/meta-data/iam/security-credentials/"
        if self.role is None:
            return reply(404)
        if call.path == roles:
            return reply(200, self.role)
        assert call.path == roles + self.role
        return reply(200, {"Code": "Success", **self.credentials()})

    def serve(self, call: Call) -> Reply:
        if call.host.startswith("sts."):
            return self.sts(call)
        assert call.headers["Authorization"].startswith("AWS4-HMAC-SHA256 Credential=ASIA")
        region = call.host.split(".")[1]
        clusters = self.clusters.get(region, [])
        if call.path == "/clusters":
            if "list" in self.denied:
                return self.access_denied()
            start = int(call.query.get("nextToken", "0"))
            page = [c["name"] for c in clusters[start : start + self.page_size]]
            more = start + self.page_size < len(clusters)
            body: dict[str, Any] = {"clusters": page}
            return reply(200, body | ({"nextToken": str(start + self.page_size)} if more else {}))
        name = call.path.removeprefix("/clusters/")
        if "describe" in self.denied:
            return self.access_denied()
        return reply(200, {"cluster": next(c for c in clusters if c["name"] == name)})

    @staticmethod
    def access_denied() -> Reply:
        kind = {"x-amzn-ErrorType": "AccessDeniedException"}
        return reply(403, {"message": "User is not authorized"}, **kind)

    def sts(self, call: Call) -> Reply:
        action = call.form["Action"]
        xmlns = 'xmlns="https://sts.amazonaws.com/doc/2011-06-15/"'
        if action == "GetCallerIdentity":
            who = call.headers["Authorization"].split("Credential=")[1].split("/")[0]
            assumed = getattr(self, "assumed", {}).get(who)
            account = assumed.split(":")[4] if assumed else "111122223333"
            role = assumed.rsplit("/", 1)[-1] if assumed else self.role
            return reply(
                200,
                f"<GetCallerIdentityResponse {xmlns}><GetCallerIdentityResult>"
                f"<Arn>arn:aws:sts::{account}:assumed-role/{role}/i-0abc</Arn>"
                f"<UserId>AROA:i-0abc</UserId><Account>{account}</Account>"
                "</GetCallerIdentityResult></GetCallerIdentityResponse>",
            )
        if "assume" in self.denied:
            return reply(
                403,
                f"<ErrorResponse {xmlns}><Error><Type>Sender</Type><Code>AccessDenied</Code>"
                "<Message>no</Message></Error></ErrorResponse>",
            )
        issued = self.credentials()
        self.assumed = getattr(self, "assumed", {}) | {issued["AccessKeyId"]: call.form["RoleArn"]}
        return reply(
            200,
            f"<{action}Response {xmlns}><{action}Result><Credentials>"
            f"<AccessKeyId>{issued['AccessKeyId']}</AccessKeyId>"
            f"<SecretAccessKey>{issued['SecretAccessKey']}</SecretAccessKey>"
            f"<SessionToken>{issued['Token']}</SessionToken>"
            f"<Expiration>{issued['Expiration']}</Expiration>"
            f"</Credentials></{action}Result></{action}Response>",
        )


SUBSCRIPTION = "11111111-2222-3333-4444-555555555555"
TENANT = "99999999-2222-3333-4444-555555555555"
PRINCIPAL = "aaaaaaaa-2222-3333-4444-555555555555"
CLIENT = "cccccccc-2222-3333-4444-555555555555"


def aks_cluster(name: str, group: str = "Shop-RG", **over: Any) -> dict[str, Any]:
    return {
        "id": f"/subscriptions/{SUBSCRIPTION}/resourcegroups/{group}"
        f"/providers/Microsoft.ContainerService/managedClusters/{name}",
        "name": name,
        "location": "westeurope",
        "properties": {
            "provisioningState": "Succeeded",
            "powerState": {"code": "Running"},
            "fqdn": f"{name}-dns-1a2b.hcp.westeurope.azmk8s.io",
            "aadProfile": {"managed": True, "enableAzureRBAC": True, "tenantID": TENANT},
        }
        | over,
    }


def jwt(claims: dict[str, Any]) -> str:
    def part(data: dict[str, Any]) -> str:
        return base64.urlsafe_b64encode(json.dumps(data).encode()).decode().rstrip("=")

    return f"{part({'alg': 'none'})}.{part(claims)}.signature"


class FakeAzure(FakeHttp):
    """A subscription with AKS clusters, a VM with a managed identity, and Entra ID."""

    def __init__(self, clock: Clock) -> None:
        super().__init__()
        self.clock = clock
        self.clusters: list[dict[str, Any]] = []
        self.page_size = 100
        self.identity = "one"  # "none", "many"
        self.denied: set[str] = set()  # "list", "ca"
        self.environment = "AzurePublicCloud"
        self.arm_host = "management.azure.com"
        self.issued = 0
        self.lifetime = timedelta(hours=24)

    def token(self, resource: str) -> str:
        self.issued += 1
        return jwt(
            {
                "aud": resource,
                "oid": PRINCIPAL,
                "appid": CLIENT,
                "n": self.issued,
                "xms_mirid": "/subscriptions/x/resourcegroups/y/providers"
                "/Microsoft.Compute/virtualMachines/kubeiq-vm",
            }
        )

    def serve_metadata(self, call: Call) -> Reply | None:
        assert call.host == "169.254.169.254"
        if call.headers.get("Metadata") != "true":
            return reply(400)
        if call.path == "/metadata/instance/compute":
            return reply(
                200,
                {
                    "name": "kubeiq-vm",
                    "resourceGroupName": "ops",
                    "subscriptionId": SUBSCRIPTION,
                    "vmScaleSetName": "",
                    "azEnvironment": self.environment,
                },
            )
        assert call.path == "/metadata/identity/oauth2/token"
        if self.identity == "none":
            return reply(
                400, {"error": "invalid_request", "error_description": "Identity not found"}
            )
        if self.identity == "many" and "client_id" not in call.query:
            text = "Multiple user assigned identities exist, please specify the clientId"
            return reply(400, {"error": "invalid_request", "error_description": text})
        return reply(
            200,
            {
                "access_token": self.token(call.query["resource"]),
                "expires_on": str(int((self.clock() + self.lifetime).timestamp())),
            },
        )

    def serve(self, call: Call) -> Reply:
        if call.host.startswith("login."):
            token = self.token(call.form["scope"])
            return reply(200, {"access_token": token, "expires_in": 3600, "token_type": "Bearer"})
        assert call.host == self.arm_host
        assert call.headers["Authorization"].startswith("Bearer ")
        if call.path.endswith("/listClusterUserCredential"):
            assert call.method == "POST"
            if "ca" in self.denied:
                return reply(403, {"error": {"code": "AuthorizationFailed", "message": "no"}})
            return reply(200, {"kubeconfigs": [{"name": "clusterUser", "value": user_config()}]})
        if "list" in self.denied:
            return reply(403, {"error": {"code": "AuthorizationFailed", "message": "no"}})
        start = int(call.query.get("$skiptoken", "0"))
        body: dict[str, Any] = {"value": self.clusters[start : start + self.page_size]}
        if start + self.page_size < len(self.clusters):
            after = start + self.page_size
            body["nextLink"] = f"https://{call.host}{call.path}?api-version=x&$skiptoken={after}"
        return reply(200, body)


def user_config(ca: str = CA_DATA) -> str:
    config = {
        "clusters": [
            {"name": "c", "cluster": {"server": "https://x", "certificate-authority-data": ca}}
        ],
        "users": [{"name": "u", "user": {"exec": {"command": "kubelogin"}}}],
    }
    return base64.b64encode(yaml.safe_dump(config).encode()).decode()
