"""The AWS identity of the machine KubeiQ runs on, and the few AWS calls KubeiQ makes with it.

Credentials come from where AWS puts them for a workload, never from saved keys: a web identity
token (IRSA), the container credentials endpoint (EKS Pod Identity, ECS task roles) or the EC2
instance metadata service, version 2 only. They are temporary and stay in memory (ADR 0027).
"""

import base64
import os
import re
import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlencode, urlsplit
from xml.etree import ElementTree

from kubeiq.clusters import cloud_commands
from kubeiq.clusters.cloud import Http, MetadataSilentError, Reply, one_line
from kubeiq.clusters.errors import CloudError
from kubeiq.clusters.sigv4 import AwsCredentials, presigned_url, query_string, signed_headers

EC2_METADATA = "http://169.254.169.254"
ECS_CREDENTIALS = "http://169.254.170.2"
POD_IDENTITY_HOSTS = ("169.254.170.23", "fd00:ec2::23")

REGION = r"^(us|eu|ap|sa|ca|me|af|il|mx|cn|us-gov|eusc-de)-[a-z]{2,20}-[0-9]{1,2}$"
ROLE_ARN = r"^arn:(aws|aws-cn|aws-us-gov|aws-eusc):iam::[0-9]{12}:role/[A-Za-z0-9_+=,.@/-]{1,512}$"
_STS_VERSION = "2011-06-15"
# Refresh this long before the end. AWS has new ones ready five minutes before.
_EARLY = timedelta(minutes=5)
# A cluster takes a token for 15 minutes from its signature.
_TOKEN_USE = timedelta(minutes=10)

NO_IDENTITY = (
    "No AWS identity found. Run KubeiQ on an EC2 instance, in EKS or in ECS with an IAM role, or "
    "connect the clusters with the connect command instead"
)
NO_ROLE = "This EC2 instance has no IAM role, so KubeiQ has no AWS identity"
SILENT = (
    "The EC2 metadata service does not answer KubeiQ. In a container its answer needs two network "
    "hops, and this instance allows one"
)


@dataclass(frozen=True)
class Instance:
    id: str
    region: str


@dataclass(frozen=True)
class Caller:
    account: str
    role_arn: str  # what an access entry names


def dns_suffix(region: str) -> str:
    if region.startswith("cn-"):
        return "amazonaws.com.cn"
    if region.startswith("eusc-"):
        return "amazonaws.eu"
    return "amazonaws.com"


def check_region(region: str) -> str:
    if not re.fullmatch(REGION, region):
        raise CloudError("That is not an AWS region. An example is us-east-1")
    return region


def role_arn_of(caller_arn: str) -> str:
    """The IAM role behind a session ARN. AWS leaves the role's path out of it."""
    match = re.fullmatch(r"arn:([a-z-]+):sts::(\d{12}):assumed-role/([^/]+)/.+", caller_arn)
    if not match:
        return caller_arn
    return f"arn:{match[1]}:iam::{match[2]}:role/{match[3]}"


def _utcnow() -> datetime:
    return datetime.now(UTC)


class Aws:
    def __init__(
        self,
        http: Http | None = None,
        env: Mapping[str, str] | None = None,
        now: Callable[[], datetime] = _utcnow,
    ) -> None:
        self._http = http or Http()
        self._env = os.environ if env is None else env
        self.now = now
        self._lock = threading.RLock()
        self._credentials: dict[str | None, AwsCredentials] = {}  # by role; None: the machine's
        self._callers: dict[str | None, Caller] = {}
        self._instance: Instance | None = None

    def region(self) -> str:
        """Where the machine is, for calls that belong to no cluster."""
        for name in ("AWS_REGION", "AWS_DEFAULT_REGION"):
            if re.fullmatch(REGION, self._env.get(name, "")):
                return self._env[name]
        instance = self.instance()
        return instance.region if instance else "us-east-1"

    def instance(self) -> Instance | None:
        """The EC2 instance KubeiQ runs on, to fill in the commands that give it a role."""
        if self._instance is None:
            try:
                reply = self._metadata("/latest/dynamic/instance-identity/document")
            except CloudError:
                return None
            data = reply.json() if reply and reply.status == 200 else {}
            if re.fullmatch(r"i-[0-9a-f]{8,32}", str(data.get("instanceId"))) and re.fullmatch(
                REGION, str(data.get("region"))
            ):
                self._instance = Instance(id=data["instanceId"], region=data["region"])
        return self._instance

    def caller(self, role_arn: str | None = None) -> Caller:
        """Who KubeiQ is to AWS. Every identity may ask this, whatever its permissions."""
        with self._lock:
            if role_arn not in self._callers:
                root = self._sts(
                    self.region(), {"Action": "GetCallerIdentity"}, self.credentials(role_arn)
                )
                arn, account = _text(root, "Arn"), _text(root, "Account")
                if not re.fullmatch(r"\d{12}", account):
                    raise CloudError("AWS sent an answer KubeiQ does not understand")
                # IRSA and an assumed role name the role in full, with its path.
                full = role_arn or (self._env.get("AWS_ROLE_ARN") if self._web_identity() else None)
                self._callers[role_arn] = Caller(account, full or role_arn_of(arn))
            return self._callers[role_arn]

    def credentials(self, role_arn: str | None = None) -> AwsCredentials:
        """Valid credentials of the machine, or of a role it assumes."""
        with self._lock:
            known = self._credentials.get(role_arn)
            if known and known.expires - self.now() > _EARLY:
                return known
            try:
                fresh = self._assume(role_arn) if role_arn else self._machine()
            except CloudError:
                if known and known.expires - self.now() > timedelta(minutes=1):
                    return known  # still good, and the next request tries again
                raise
            self._credentials[role_arn] = fresh
            if role_arn is None and known and known.access_key != fresh.access_key:
                self._callers.pop(None, None)  # the instance may have been given another role
            return fresh

    def eks(
        self, region: str, path: str, params: Mapping[str, str], role_arn: str | None = None
    ) -> Reply:
        """GET from the EKS API of a region."""
        url = f"https://eks.{check_region(region)}.{dns_suffix(region)}{path}"
        if params:
            url += f"?{query_string(params)}"
        headers = signed_headers(
            self.credentials(role_arn),
            method="GET",
            url=url,
            region=region,
            service="eks",
            now=self.now(),
        )
        return self._http.api("GET", url, headers)

    def eks_token(
        self, region: str, cluster: str, role_arn: str | None = None
    ) -> tuple[str, datetime]:
        """(token, when to make a new one). The token is a presigned question to AWS, "who is
        this?", that the cluster asks and that only works for the cluster named in it."""
        credentials, now = self.credentials(role_arn), self.now()
        url = presigned_url(
            credentials,
            url=f"https://sts.{check_region(region)}.{dns_suffix(region)}/",
            params={"Action": "GetCallerIdentity", "Version": _STS_VERSION},
            region=region,
            service="sts",
            now=now,
            expires=60,
            headers={"x-k8s-aws-id": cluster},
        )
        token = "k8s-aws-v1." + base64.urlsafe_b64encode(url.encode()).decode().rstrip("=")
        return token, min(now + _TOKEN_USE, credentials.expires - timedelta(minutes=1))

    # Where the machine's credentials come from.

    def _web_identity(self) -> bool:
        return bool(self._env.get("AWS_WEB_IDENTITY_TOKEN_FILE") and self._env.get("AWS_ROLE_ARN"))

    def _machine(self) -> AwsCredentials:
        if self._web_identity():
            return self._from_web_identity()
        if self._env.get("AWS_CONTAINER_CREDENTIALS_RELATIVE_URI") or self._env.get(
            "AWS_CONTAINER_CREDENTIALS_FULL_URI"
        ):
            return self._from_container()
        return self._from_instance()

    def _from_web_identity(self) -> AwsCredentials:
        role = self._env["AWS_ROLE_ARN"]
        root = self._sts(
            self.region(),
            {
                "Action": "AssumeRoleWithWebIdentity",
                "RoleArn": role,
                "RoleSessionName": "kubeiq",
                "WebIdentityToken": _read(self._env["AWS_WEB_IDENTITY_TOKEN_FILE"]),
            },
            None,
            denied=f"AWS did not accept this pod's service account for the role {role}. Check the "
            "role's trust policy: the cluster's OIDC provider, the namespace and the account name",
        )
        return _from_sts(root)

    def _from_container(self) -> AwsCredentials:
        relative = self._env.get("AWS_CONTAINER_CREDENTIALS_RELATIVE_URI")
        if relative:
            if not relative.startswith("/"):
                raise CloudError("AWS_CONTAINER_CREDENTIALS_RELATIVE_URI is not a path")
            url = ECS_CREDENTIALS + relative
        else:
            url = self._env["AWS_CONTAINER_CREDENTIALS_FULL_URI"]
            parts = urlsplit(url)
            if parts.scheme != "http" or parts.hostname not in POD_IDENTITY_HOSTS:
                raise CloudError(
                    "AWS_CONTAINER_CREDENTIALS_FULL_URI is not the address of EKS Pod Identity"
                )
        headers = {}
        if token_file := self._env.get("AWS_CONTAINER_AUTHORIZATION_TOKEN_FILE"):
            headers["Authorization"] = _read(token_file)
        elif token := self._env.get("AWS_CONTAINER_AUTHORIZATION_TOKEN"):
            headers["Authorization"] = token
        try:
            reply = self._http.metadata("GET", url, headers)
        except MetadataSilentError:
            reply = None
        if reply is None or reply.status != 200:
            raise CloudError(
                "This container has an IAM role, but AWS did not give KubeiQ its credentials. "
                "Check the task role, or the EKS Pod Identity association and its agent"
            )
        return _from_json(reply.json())

    def _from_instance(self) -> AwsCredentials:
        path = "/latest/meta-data/iam/security-credentials/"
        reply = self._metadata(path)
        if reply is None:
            raise CloudError(NO_IDENTITY)
        role = reply.body.decode(errors="replace").strip().split("\n")[0]
        if reply.status == 200 and role:
            reply = self._metadata(path + quote(role, safe=""))
            data = reply.json() if reply and reply.status == 200 else {}
            if data.get("Code", "Success") == "Success" and data.get("AccessKeyId"):
                return _from_json(data)
            raise CloudError(
                f"AWS did not give this instance the credentials of its role {one_line(role, 64)}. "
                "Check that the role exists and that EC2 may assume it"
            )
        instance = self.instance()
        if instance is None:
            raise CloudError(NO_IDENTITY)
        raise CloudError(NO_ROLE, cloud_commands.instance_role(instance.region, instance.id))

    def _metadata(self, path: str) -> Reply | None:
        """IMDSv2: a session token first, then the question. There is no fallback to version 1."""
        try:
            session = self._http.metadata(
                "PUT",
                f"{EC2_METADATA}/latest/api/token",
                {"X-aws-ec2-metadata-token-ttl-seconds": "300"},
            )
            if session is None or session.status != 200:
                return None  # not EC2: other clouds use the same address
            token = session.body.decode("ascii", errors="replace").strip()
            return self._http.metadata(
                "GET", f"{EC2_METADATA}{path}", {"X-aws-ec2-metadata-token": token}
            )
        except MetadataSilentError:
            raise CloudError(
                SILENT, [cloud_commands.metadata_hops("<region>", "<instance-id>")]
            ) from None

    def _assume(self, role_arn: str) -> AwsCredentials:
        if not re.fullmatch(ROLE_ARN, role_arn):
            raise CloudError("That is not the ARN of an IAM role")
        machine = self.caller().role_arn
        root = self._sts(
            self.region(),
            {"Action": "AssumeRole", "RoleArn": role_arn, "RoleSessionName": "kubeiq"},
            self.credentials(),
            denied=f"{machine} may not assume {role_arn}. The role must exist and trust KubeiQ's "
            "role, and KubeiQ's role must be allowed to assume it. Run the first command in the "
            "role's account, the second in KubeiQ's",
            commands=cloud_commands.assume_role(machine, role_arn),
        )
        return _from_sts(root)

    def _sts(
        self,
        region: str,
        params: dict[str, str],
        credentials: AwsCredentials | None,
        denied: str | None = None,
        commands: list[str] | None = None,
    ) -> ElementTree.Element:
        url = f"https://sts.{region}.{dns_suffix(region)}/"
        body = urlencode({**params, "Version": _STS_VERSION}).encode()
        headers = {"Content-Type": "application/x-www-form-urlencoded; charset=utf-8"}
        if credentials:
            headers = signed_headers(
                credentials,
                method="POST",
                url=url,
                region=region,
                service="sts",
                now=self.now(),
                headers=headers,
                body=body,
            )
        reply = self._http.api("POST", url, headers, body)
        root = _xml(reply.body)
        if reply.status == 200 and root is not None:
            return root
        code = _text(root, "Code") if root is not None else ""
        if denied and code in ("AccessDenied", "InvalidIdentityToken", "IDPRejectedClaim"):
            raise CloudError(denied, commands)
        raise CloudError(refused(reply.status, code, "AWS STS"))


def refused(status: int, code: str, service: str) -> str:
    """Errors any AWS service gives for a request it does not accept."""
    if code in ("SignatureDoesNotMatch", "InvalidSignatureException", "RequestExpired"):
        return "AWS did not accept KubeiQ's signature. Check that this machine's clock is right"
    if code in ("InvalidClientTokenId", "UnrecognizedClientException"):
        return (
            "AWS does not know KubeiQ's credentials in this region. Check that the region is "
            "turned on in the account"
        )
    if code in ("ExpiredToken", "ExpiredTokenException"):
        return "KubeiQ's AWS credentials have expired. They renew within a few minutes"
    if status == 429 or "Throttl" in code:
        return "AWS is limiting requests. KubeiQ tries again in a few minutes"
    return f"{service} error ({status}{f', {one_line(code, 60)}' if code else ''})"


def _read(path: str) -> str:
    try:
        return Path(path).read_text().strip()
    except (OSError, ValueError):
        raise CloudError(f"KubeiQ cannot read its AWS identity token at {path}") from None


def _xml(body: bytes) -> ElementTree.Element | None:
    if b"<!" in body:  # no entities or document types: STS sends neither
        return None
    try:
        return ElementTree.fromstring(body)  # noqa: S314 - from AWS over TLS, no entities
    except ElementTree.ParseError:
        return None


def _text(root: ElementTree.Element, name: str) -> str:
    for element in root.iter():
        if element.tag.rsplit("}", 1)[-1] == name:
            return (element.text or "").strip()
    return ""


def _from_sts(root: ElementTree.Element) -> AwsCredentials:
    return _credentials(
        *(_text(root, n) for n in ("AccessKeyId", "SecretAccessKey", "SessionToken", "Expiration"))
    )


def _from_json(data: dict[str, Any]) -> AwsCredentials:
    names = ("AccessKeyId", "SecretAccessKey", "Token", "Expiration")
    return _credentials(*(str(data.get(n) or "") for n in names))


def _credentials(access_key: str, secret_key: str, token: str, expires: str) -> AwsCredentials:
    try:
        end = datetime.fromisoformat(expires)
        if access_key and secret_key and token and end.tzinfo:
            return AwsCredentials(access_key, secret_key, token, end)
    except ValueError:
        pass
    raise CloudError("AWS sent credentials KubeiQ cannot use")
