"""What the clusters of a cloud have in common when KubeiQ connects with its machine's identity.

A source lists the clusters of the scopes an admin chose (an AWS region, an Azure subscription)
through the cloud's API and signs every request to a cluster with a short-lived token. Nothing is
stored but the names of the scopes; tokens live in memory only (ADR 0011, ADR 0027).
"""

import base64
import binascii
import hashlib
import json
import ssl
import tempfile
import threading
from abc import abstractmethod
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import requests
from cryptography import x509
from kubernetes.client import ApiClient, Configuration
from kubernetes.client.exceptions import ApiException
from loguru import logger
from pydantic import BaseModel, Field
from requests.exceptions import ConnectionError as RequestsConnectionError
from requests.exceptions import ReadTimeout, RequestException
from urllib3.exceptions import HTTPError as Urllib3Error
from urllib3.exceptions import MaxRetryError, SSLError

from kubeiq.clusters.base import ClusterInfo, ClusterNotFoundError, ClusterSource, ClusterStatus
from kubeiq.clusters.errors import CloudError

API_TIMEOUT = 15
METADATA_TIMEOUT = 2  # link-local: it answers at once or not at all
MAX_CLUSTERS = 500  # per scope

RESTRICTED = (
    "The cluster's API server accepts connections from chosen addresses only, and KubeiQ does not "
    "reach it. Add the public address of KubeiQ's machine to that list"
)


class MetadataSilentError(Exception):
    """The metadata service took the request and never answered."""


@dataclass(frozen=True)
class Reply:
    status: int
    body: bytes = field(repr=False)  # may hold credentials
    headers: Mapping[str, str] = field(default_factory=dict)

    def json(self) -> dict[str, Any]:
        """The JSON object in the body, or an empty one."""
        try:
            data = json.loads(self.body)
        except ValueError:
            return {}
        return data if isinstance(data, dict) else {}


class Http:
    """Requests to the clouds. Redirects are never followed: a token must not leave with one."""

    def api(
        self, method: str, url: str, headers: Mapping[str, str], body: bytes | None = None
    ) -> Reply:
        """A cloud's public API, over HTTPS with its certificate checked."""
        if not url.startswith("https://"):
            raise ValueError("Cloud APIs are called over HTTPS only")
        try:
            with requests.Session() as session:
                response = session.request(
                    method,
                    url,
                    headers=dict(headers),
                    data=body,
                    timeout=API_TIMEOUT,
                    allow_redirects=False,
                    auth=_keep_headers,
                )
        except RequestException as exc:
            # Never the exception's own text: it can hold the request.
            host = urlsplit(url).hostname
            logger.debug("Request to {} failed: {}", host, type(exc).__name__)
            raise CloudError(
                f"KubeiQ could not reach {host}. Check its network access to the internet"
            ) from None
        return Reply(response.status_code, response.content, response.headers)

    def metadata(self, method: str, url: str, headers: Mapping[str, str]) -> Reply | None:
        """The machine's metadata service, never through a proxy. None: there is none here."""
        try:
            with requests.Session() as session:
                session.trust_env = False
                response = session.request(
                    method,
                    url,
                    headers=dict(headers),
                    timeout=METADATA_TIMEOUT,
                    allow_redirects=False,
                )
        except ReadTimeout:
            raise MetadataSilentError from None
        except RequestsConnectionError:  # also a connect timeout: nothing at this address
            return None
        except RequestException:
            return None
        return Reply(response.status_code, response.content, response.headers)


def _keep_headers(request: requests.PreparedRequest) -> requests.PreparedRequest:
    """Without this, requests replaces our Authorization header with one from ~/.netrc."""
    return request


def one_line(text: object, limit: int = 160) -> str:
    return " ".join(str(text).split())[:limit]


def certificate(data: object) -> bytes:
    """A cluster's CA from the cloud's base64. Raises CloudError when it is not a certificate, so
    a client is never built that would fall back to other CAs."""
    try:
        pem = base64.b64decode(str(data or ""), validate=True)
        if x509.load_pem_x509_certificates(pem):
            return pem
    except (ValueError, binascii.Error):
        pass
    raise CloudError("The cloud returned no usable certificate authority for this cluster")


def https_server(address: object) -> str:
    """The API server address a cloud returned, as https://host. Raises CloudError otherwise."""
    text = str(address or "")
    parts = urlsplit(text if "://" in text else f"https://{text}")
    host = parts.hostname or ""
    try:
        port = parts.port
    except ValueError:
        port = -1
    plain = parts.path in ("", "/") and not (parts.query or parts.fragment or parts.username)
    valid = all(c.isascii() and (c.isalnum() or c in ".-") for c in host)
    if parts.scheme != "https" or not host or not plain or not valid or port not in (None, 443):
        raise CloudError("The cloud returned an API server address KubeiQ cannot use")
    return f"https://{host}"


def bearer_client(server: str, ca: bytes, ca_dir: Path, token: Callable[[], str]) -> ApiClient:
    """A client that trusts only ``ca`` and asks for the token before every request."""
    ca_file = ca_dir / f"{hashlib.sha256(ca).hexdigest()[:32]}.crt"
    ca_file.write_bytes(ca)
    configuration = Configuration()
    configuration.host = server
    configuration.ssl_ca_cert = str(ca_file)
    configuration.api_key_prefix["authorization"] = "Bearer"
    configuration.api_key["authorization"] = ""

    def refresh(config: Configuration) -> None:
        config.api_key["authorization"] = token()

    configuration.refresh_api_key_hook = refresh  # type: ignore[assignment]
    return ApiClient(configuration)


@dataclass(frozen=True)
class CloudCluster:
    id: str
    name: str
    scope: str  # the key of the scope it was found in
    location: str
    server: str = ""
    ca: bytes = b""
    private: bool = False  # no public endpoint
    restricted: bool = False  # public, for chosen addresses only


@dataclass(frozen=True)
class Blocked[C: CloudCluster]:
    """A cluster KubeiQ found but cannot connect to, and why."""

    cluster: C
    reason: str
    grant: bool = False  # the access commands fix it
    passing: bool = False  # an error that may pass: what was known before stays


@dataclass(frozen=True)
class Found[C: CloudCluster]:
    clusters: list[C]
    blocked: list[Blocked[C]]


class SkippedCluster(BaseModel):
    name: str
    location: str
    reason: str


class ScopeState(BaseModel):
    """A saved scope: how many clusters it has, and what is wrong."""

    clusters: int = 0
    error: str | None = None
    skipped: list[SkippedCluster] = Field(default_factory=list)


class CloudClusterCheck(BaseModel):
    """One cluster as KubeiQ sees it, with the commands for what is missing."""

    name: str
    location: str
    reachable: bool = False
    version: str | None = None
    can_read: bool | None = None
    error: str | None = None
    commands: list[str] = Field(default_factory=list)


class CloudCheck(BaseModel):
    error: str | None = None  # the scope itself: no identity, no permission to list
    commands: list[str] = Field(default_factory=list)
    clusters: list[CloudClusterCheck] = Field(default_factory=list)


class CloudSource[S: BaseModel, C: CloudCluster](ClusterSource):
    cloud: str  # the name users know

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._discovering = threading.Lock()
        self._scopes: dict[str, S] = {}
        self._clusters: dict[str, C] = {}
        self._blocked: dict[str, list[Blocked[C]]] = {}
        self._errors: dict[str, str] = {}
        self._clients: dict[str, tuple[C, ApiClient]] = {}
        self._ca_dir = Path(tempfile.mkdtemp(prefix=f"kubeiq-{self.method.value}-"))

    @abstractmethod
    def key(self, scope: S) -> str:
        """What tells one scope from another."""

    @abstractmethod
    def _find(self, scope: S) -> Found[C]:
        """The scope's clusters, from the cloud's API. Raises CloudError."""

    @abstractmethod
    def _token(self, cluster: C) -> str:
        """A valid token for the cluster's API server. Raises CloudError."""

    @abstractmethod
    def _no_access(self, cluster: C) -> str:
        """Why the cluster refuses KubeiQ, in one sentence."""

    @abstractmethod
    def _private(self, cluster: C) -> str:
        """What to do about a private cluster KubeiQ does not reach."""

    @abstractmethod
    def grant(self, cluster: C, connect_url: str) -> list[str]:
        """The commands that let KubeiQ read the cluster."""

    @property
    def scopes(self) -> list[S]:
        return list(self._scopes.values())

    def set_scopes(self, scopes: list[S]) -> None:
        with self._lock:
            self._scopes = {self.key(s): s for s in scopes}
            self._drop_removed()

    def list_clusters(self) -> list[ClusterInfo]:
        return [
            ClusterInfo(id=c.id, name=c.name, method=self.method, server=c.server)
            for c in sorted(self._clusters.values(), key=lambda c: c.id)
        ]

    def api_client(self, cluster_id: str) -> ApiClient:
        cluster = self._clusters.get(cluster_id)
        if cluster is None:
            raise ClusterNotFoundError(cluster_id)
        with self._lock:
            known = self._clients.get(cluster_id)
            if known is None or known[0] != cluster:  # a new address or CA needs a new client
                known = (cluster, self.client(cluster))
                self._clients[cluster_id] = known
            return known[1]

    def client(self, cluster: C) -> ApiClient:
        return bearer_client(cluster.server, cluster.ca, self._ca_dir, lambda: self._token(cluster))

    def explain(self, cluster_id: str, exc: Exception) -> ClusterStatus | None:
        cluster = self._clusters.get(cluster_id)
        return self.explain_for(cluster, exc) if cluster else None

    def explain_for(self, cluster: C, exc: Exception) -> ClusterStatus | None:
        if isinstance(exc, ApiException) and exc.status in (401, 403):
            return ClusterStatus(reachable=True, can_read=False, error=self._no_access(cluster))
        if _network_error(exc) and (cluster.private or cluster.restricted):
            error = self._private(cluster) if cluster.private else RESTRICTED
            return ClusterStatus(reachable=False, error=error)
        return None

    def status(self, scope: S) -> ScopeState:
        key = self.key(scope)
        return ScopeState(
            clusters=sum(c.scope == key for c in list(self._clusters.values())),
            error=self._errors.get(key),
            skipped=[
                SkippedCluster(name=b.cluster.name, location=b.cluster.location, reason=b.reason)
                for b in self._blocked.get(key, [])
            ],
        )

    # Blocking calls to the cloud below: run them in a thread.

    def find(self, scope: S) -> Found[C]:
        """The scope's clusters without saving anything. Raises CloudError."""
        try:
            return self._find(scope)
        except (KeyError, TypeError, AttributeError, ValueError) as exc:
            logger.warning("{} sent an unexpected answer: {}", self.cloud, type(exc).__name__)
            raise CloudError(f"{self.cloud} sent an answer KubeiQ does not understand") from None

    def discover(self) -> None:
        """List the clusters of every saved scope. When the cloud does not answer, the clusters
        already known stay: they may still work, and the scope shows the error."""
        with self._discovering:
            for key, scope in list(self._scopes.items()):
                try:
                    found = self.find(scope)
                except CloudError as exc:
                    logger.warning("{} discovery failed for {}: {}", self.cloud, key, exc)
                    with self._lock:
                        self._errors[key] = str(exc)
                        self._drop_removed()
                    continue
                self._store(key, found)

    def _store(self, key: str, found: Found[C]) -> None:
        with self._lock:
            unclear = {b.cluster.id for b in found.blocked if b.passing}
            kept = {i: c for i, c in self._clusters.items() if c.scope != key or i in unclear}
            # Two scopes can hold the same cluster (two roles in one account): the first one wins.
            self._clusters = {**{c.id: c for c in found.clusters}, **kept}
            self._blocked[key] = [b for b in found.blocked if b.cluster.id not in kept]
            self._errors.pop(key, None)
            self._drop_removed()

    def _drop_removed(self) -> None:
        self._clusters = {i: c for i, c in self._clusters.items() if c.scope in self._scopes}
        self._blocked = {k: b for k, b in self._blocked.items() if k in self._scopes}
        self._errors = {k: e for k, e in self._errors.items() if k in self._scopes}
        self._clients = {i: c for i, c in self._clients.items() if i in self._clusters}


def _network_error(exc: Exception) -> bool:
    """The address does not answer, as opposed to answering with the wrong certificate."""
    reason = exc.reason if isinstance(exc, MaxRetryError) else exc
    if isinstance(reason, SSLError | ssl.SSLError):
        return False
    return isinstance(exc, Urllib3Error | OSError)
