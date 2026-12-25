"""The Azure identity of the machine KubeiQ runs on, and the few Azure calls KubeiQ makes with it.

Tokens come from the instance metadata service (a managed identity of a VM or scale set) or from
Microsoft Entra ID in exchange for the pod's service account token (workload identity). They stay
in memory, and there is no client secret anywhere (ADR 0027).
"""

import base64
import json
import os
import re
import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import urlencode, urlsplit

from kubeiq.clusters.cloud import Http, MetadataSilentError, one_line
from kubeiq.clusters.errors import CloudError

AZURE_METADATA = "http://169.254.169.254/metadata"
# The Microsoft Entra application of every AKS API server, the same in all of Azure.
AKS_SERVER = "6dae42f8-4368-4678-94ff-3960e28e3630"

GUID = r"^[0-9a-fA-F]{8}(-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}$"
_EARLY = timedelta(minutes=5)

NO_IDENTITY = (
    "No Azure identity found. Run KubeiQ on an Azure VM with a managed identity, or in AKS with "
    "workload identity, or connect the clusters with the connect command instead"
)
NO_VM_IDENTITY = "This VM has no managed identity, so KubeiQ has no Azure identity"
MANY_IDENTITIES = (
    "This machine has several managed identities. Enter the client ID of the one KubeiQ should use"
)


@dataclass(frozen=True)
class AzureCloud:
    arm: str
    login: str


PUBLIC = AzureCloud("https://management.azure.com", "https://login.microsoftonline.com")
CLOUDS = {
    "AzurePublicCloud": PUBLIC,
    "AzureUSGovernmentCloud": AzureCloud(
        "https://management.usgovcloudapi.net", "https://login.microsoftonline.us"
    ),
    "AzureChinaCloud": AzureCloud(
        "https://management.chinacloudapi.cn", "https://login.partner.microsoftonline.cn"
    ),
}


@dataclass(frozen=True)
class AzureToken:
    value: str = field(repr=False)
    expires: datetime


@dataclass(frozen=True)
class Principal:
    id: str  # the object ID role assignments name
    client_id: str | None
    name: str | None


@dataclass(frozen=True)
class AzureVm:
    name: str
    resource_group: str
    subscription_id: str
    scale_set: bool
    cloud: str


def is_guid(value: object) -> bool:
    return isinstance(value, str) and re.fullmatch(GUID, value) is not None


def _utcnow() -> datetime:
    return datetime.now(UTC)


class Azure:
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
        self._tokens: dict[tuple[str, str | None], AzureToken] = {}  # by resource and client ID
        self._vm: AzureVm | None = None

    def cloud(self) -> AzureCloud:
        """Which Azure this is: public, US Government or China. Only their own hosts are used."""
        if self._workload():
            authority = self._env.get("AZURE_AUTHORITY_HOST") or PUBLIC.login
            for cloud in CLOUDS.values():
                if authority.rstrip("/") == cloud.login:
                    return cloud
            raise CloudError("AZURE_AUTHORITY_HOST is not a Microsoft Entra ID address")
        vm = self.vm()
        return CLOUDS.get(vm.cloud, PUBLIC) if vm else PUBLIC

    def vm(self) -> AzureVm | None:
        """The VM KubeiQ runs on, to fill in the command that gives it an identity."""
        if self._vm is None:
            try:
                reply = self._http.metadata(
                    "GET",
                    f"{AZURE_METADATA}/instance/compute?api-version=2021-02-01",
                    {"Metadata": "true"},
                )
            except MetadataSilentError:
                return None
            data = reply.json() if reply and reply.status == 200 else {}
            scale_set = str(data.get("vmScaleSetName") or "")
            name = scale_set or str(data.get("name") or "")
            if name and data.get("resourceGroupName") and is_guid(data.get("subscriptionId")):
                self._vm = AzureVm(
                    name=name,
                    resource_group=str(data["resourceGroupName"]),
                    subscription_id=data["subscriptionId"].lower(),
                    scale_set=bool(scale_set),
                    cloud=str(data.get("azEnvironment") or ""),
                )
        return self._vm

    def principal(self, client_id: str | None = None) -> Principal:
        """Who KubeiQ is to Azure, from its own token. Nothing is decided by it: it fills in the
        commands, and Azure checks the token."""
        claims = _claims(self.token(self.cloud().arm, client_id))
        oid, app = claims.get("oid"), claims.get("appid") or claims.get("azp")
        if not is_guid(oid):
            raise CloudError("Azure sent a token KubeiQ cannot use")
        resource = str(claims.get("xms_mirid") or "")
        return Principal(
            id=str(oid).lower(),
            client_id=str(app).lower() if is_guid(app) else None,
            name=one_line(resource.rsplit("/", 1)[-1], 90) or None,
        )

    def token(self, resource: str, client_id: str | None = None) -> str:
        """A valid token for a resource, made anew before the old one ends."""
        key = (resource, client_id)
        with self._lock:
            known = self._tokens.get(key)
            if known and known.expires - self.now() > _EARLY:
                return known.value
            try:
                fresh = (
                    self._from_workload(resource, client_id)
                    if self._workload()
                    else self._from_metadata(resource, client_id)
                )
            except CloudError:
                if known and known.expires - self.now() > timedelta(minutes=1):
                    return known.value  # still good, and the next request tries again
                raise
            self._tokens[key] = fresh
            return fresh.value

    def arm(
        self, method: str, url: str, client_id: str | None = None
    ) -> tuple[int, dict[str, Any]]:
        """Call Azure Resource Manager: (status, JSON body). ``url`` is a path, or the address of
        a next page, which must be on the same host: the token goes nowhere else."""
        base = self.cloud().arm
        if url.startswith("/"):
            url = base + url
        parts = urlsplit(url)
        if f"{parts.scheme}://{parts.netloc}" != base:
            raise CloudError("Azure sent the address of a next page that is not its own")
        headers = {"Authorization": f"Bearer {self.token(base, client_id)}"}
        body = None
        if method == "POST":
            headers["Content-Type"] = "application/json"
            body = b""
        reply = self._http.api(method, url, headers, body)
        return reply.status, reply.json()

    def _workload(self) -> bool:
        names = ("AZURE_FEDERATED_TOKEN_FILE", "AZURE_TENANT_ID", "AZURE_CLIENT_ID")
        return all(self._env.get(n) for n in names)

    def _from_workload(self, resource: str, client_id: str | None) -> AzureToken:
        tenant = self._env["AZURE_TENANT_ID"]
        client = client_id or self._env["AZURE_CLIENT_ID"]
        if not (is_guid(tenant) and is_guid(client)):
            raise CloudError("AZURE_TENANT_ID and AZURE_CLIENT_ID must be IDs")
        path = self._env["AZURE_FEDERATED_TOKEN_FILE"]
        try:
            assertion = Path(path).read_text().strip()
        except (OSError, ValueError):
            raise CloudError(f"KubeiQ cannot read its Azure identity token at {path}") from None
        body = urlencode(
            {
                "grant_type": "client_credentials",
                "client_id": client,
                "scope": f"{resource}/.default",
                "client_assertion_type": "urn:ietf:params:oauth:client-assertion-type:jwt-bearer",
                "client_assertion": assertion,
            }
        ).encode()
        reply = self._http.api(
            "POST",
            f"{self.cloud().login}/{tenant}/oauth2/v2.0/token",
            {"Content-Type": "application/x-www-form-urlencoded"},
            body,
        )
        if reply.status != 200:
            raise CloudError(
                f"Microsoft Entra ID did not accept this pod's service account for the identity "
                f"{client}. Check its federated credential: the issuer, the namespace and the "
                "service account name"
            )
        return self._parse(reply.json())

    def _from_metadata(self, resource: str, client_id: str | None) -> AzureToken:
        query = {"api-version": "2018-02-01", "resource": resource}
        if client_id:
            if not is_guid(client_id):
                raise CloudError("That is not a client ID")
            query["client_id"] = client_id
        try:
            reply = self._http.metadata(
                "GET",
                f"{AZURE_METADATA}/identity/oauth2/token?{urlencode(query)}",
                {"Metadata": "true"},
            )
        except MetadataSilentError:
            raise CloudError(
                "The Azure metadata service did not answer in time. KubeiQ tries again"
            ) from None
        if reply is None:
            raise CloudError(NO_IDENTITY)
        if reply.status == 200:
            return self._parse(reply.json())
        # Other clouds use the same address for their own metadata service.
        if self.vm() is None:
            raise CloudError(NO_IDENTITY)
        reason = str(reply.json().get("error_description") or "").lower()
        if "multiple" in reason:
            raise CloudError(MANY_IDENTITIES)
        if client_id and reply.status == 400:
            raise CloudError(f"This machine has no managed identity with the client ID {client_id}")
        if "not found" in reason or reply.status == 404:
            raise CloudError(NO_VM_IDENTITY)
        raise CloudError(f"Azure did not give this machine a token ({reply.status}). Try again")

    def _parse(self, data: dict[str, Any]) -> AzureToken:
        """The metadata service says when a token ends, Entra ID for how long it is good."""
        value = data.get("access_token")
        try:
            if data.get("expires_on"):
                end = datetime.fromtimestamp(int(data["expires_on"]), UTC)
            else:
                end = self.now() + timedelta(seconds=int(data["expires_in"]))
        except (KeyError, TypeError, ValueError, OverflowError, OSError):
            end = None
        if not isinstance(value, str) or not value or end is None:
            raise CloudError("Azure sent a token KubeiQ cannot use")
        return AzureToken(value, end)


def _claims(token: str) -> dict[str, Any]:
    try:
        payload = token.split(".")[1]
        data = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    except (IndexError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}
