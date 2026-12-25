"""Cluster source for Amazon EKS through the machine's IAM role (ADR 0027).

The EKS API lists the clusters of the regions an admin chose, and every request to a cluster
carries a token made from the machine's temporary credentials. Nothing is stored.
"""

import re
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import Any

from pydantic import BaseModel, Field, field_validator

from kubeiq.clusters import cloud_commands
from kubeiq.clusters.aws import REGION, ROLE_ARN, Aws, refused
from kubeiq.clusters.base import ConnectionMethod
from kubeiq.clusters.cloud import (
    MAX_CLUSTERS,
    Blocked,
    CloudCluster,
    CloudSource,
    Found,
    ScopeState,
    certificate,
    https_server,
)
from kubeiq.clusters.errors import CloudError

_NAME = re.compile(r"[0-9A-Za-z][A-Za-z0-9_-]{0,99}")


class EksScope(BaseModel):
    region: str = Field(pattern=REGION, max_length=32)
    # A role to assume first, for clusters of another account. None: the machine's own role.
    role_arn: str | None = Field(default=None, pattern=ROLE_ARN)

    @field_validator("role_arn", mode="before")
    @classmethod
    def _blank(cls, value: object) -> object:
        return (value.strip() or None) if isinstance(value, str) else value


class EksScopeStatus(EksScope, ScopeState):
    pass


class EksIdentity(BaseModel):
    role_arn: str | None = None
    account: str | None = None
    region: str | None = None  # where KubeiQ runs, to start from
    error: str | None = None
    commands: list[str] = Field(default_factory=list)  # what gives this machine an identity


@dataclass(frozen=True)
class EksCluster(CloudCluster):
    role_arn: str | None = None
    auth_mode: str | None = None


class EksSource(CloudSource[EksScope, EksCluster]):
    method = ConnectionMethod.EKS
    cloud = "AWS"

    def __init__(self, aws: Aws | None = None) -> None:
        super().__init__()
        self._aws = aws or Aws()
        self._token_lock = threading.Lock()
        self._tokens: dict[tuple[str, str, str | None], tuple[str, datetime]] = {}

    def key(self, scope: EksScope) -> str:
        return f"{scope.region} {scope.role_arn or ''}".strip()

    def identity(self) -> EksIdentity:
        """Which role KubeiQ runs as. Blocking: it asks AWS."""
        try:
            caller = self._aws.caller()
        except CloudError as exc:
            return EksIdentity(error=str(exc), commands=exc.commands)
        return EksIdentity(
            role_arn=caller.role_arn, account=caller.account, region=self._aws.region()
        )

    def grant(self, cluster: EksCluster, connect_url: str) -> list[str]:
        role = self._aws.caller(cluster.role_arn).role_arn
        return cloud_commands.eks_read(cluster.name, cluster.location, role, cluster.auth_mode)

    def _find(self, scope: EksScope) -> Found[EksCluster]:
        names: list[str] = []
        params = {"maxResults": "100"}
        while len(names) < MAX_CLUSTERS:
            page = self._get(scope, "/clusters", params)
            names += [n for n in page.get("clusters") or [] if _NAME.fullmatch(str(n))]
            if not page.get("nextToken"):
                break
            params["nextToken"] = str(page["nextToken"])
        with ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(lambda name: self._describe(scope, name), names))
        return Found(
            [r for r in results if isinstance(r, EksCluster)],
            [r for r in results if isinstance(r, Blocked)],
        )

    def _describe(self, scope: EksScope, name: str) -> EksCluster | Blocked[EksCluster]:
        account = self._aws.caller(scope.role_arn).account
        base = EksCluster(
            id=self.make_id(f"{account}/{scope.region}/{name}"),
            name=name,
            scope=self.key(scope),
            location=scope.region,
            role_arn=scope.role_arn,
        )
        try:
            item: dict[str, Any] = self._get(scope, f"/clusters/{name}", {}).get("cluster") or {}
            ca = (item.get("certificateAuthority") or {}).get("data")
            if not item.get("endpoint") or not ca:
                state = str(item.get("status") or "").lower()
                reason = "It is still being created" if state == "creating" else "It has no API yet"
                return Blocked(base, reason)
            network = item.get("resourcesVpcConfig") or {}
            return replace(
                base,
                server=https_server(item["endpoint"]),
                ca=certificate(ca),
                private=not network.get("endpointPublicAccess", True),
                restricted="0.0.0.0/0" not in (network.get("publicAccessCidrs") or ["0.0.0.0/0"]),
                auth_mode=(item.get("accessConfig") or {}).get("authenticationMode"),
            )
        except CloudError as exc:
            return Blocked(base, str(exc), passing=True)

    def _get(self, scope: EksScope, path: str, params: dict[str, str]) -> dict[str, Any]:
        reply = self._aws.eks(scope.region, path, params, scope.role_arn)
        if reply.status == 200:
            return reply.json()
        kind = reply.headers.get("x-amzn-ErrorType") or reply.json().get("__type") or ""
        code = str(kind).split(":")[0].rsplit("#", 1)[-1]
        if code.startswith("AccessDenied"):
            role = self._aws.caller(scope.role_arn).role_arn
            raise CloudError(
                f"{role} may not list EKS clusters. It needs eks:ListClusters and "
                "eks:DescribeCluster",
                cloud_commands.eks_list(role),
            )
        raise CloudError(refused(reply.status, code, "Amazon EKS"))

    def _token(self, cluster: EksCluster) -> str:
        key = (cluster.location, cluster.name, cluster.role_arn)
        with self._token_lock:
            token, until = self._tokens.get(key, ("", datetime.min.replace(tzinfo=UTC)))
            if until <= self._aws.now():
                token, until = self._aws.eks_token(*key)
                self._tokens[key] = (token, until)
            return token

    def _no_access(self, cluster: EksCluster) -> str:
        return (
            "The cluster does not let KubeiQ's IAM role read it: an access entry with the view "
            "policy is missing. Fix, in Settings under Clusters, shows the commands"
        )

    def _private(self, cluster: EksCluster) -> str:
        return (
            "The cluster's API server is private and KubeiQ does not reach it. Run KubeiQ in the "
            "cluster's VPC or one connected to it, and allow it in the cluster's security group"
        )
