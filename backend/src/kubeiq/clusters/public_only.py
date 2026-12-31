"""On KubeiQ Cloud, a cluster's API server is somebody else's address: never trust where it leads.

``hosted.check_public`` looks at the address once, when a client is built. That is not enough for
a client that lives for hours: the name can answer differently later, and the server can answer
with a redirect to an address inside our network, whose body would come back as logs or YAML.

So the client built here (``harden``):

- talks HTTPS only, with the certificate checked against the name in the address;
- never follows a redirect, on plain requests or on WebSockets (exec and file transfer);
- looks the name up at every new connection, refuses it unless every address is public, and
  connects to the very address it checked (as ``core/public_https`` does).

Self-hosted KubeiQ never comes through here: its clusters are meant to be on its own network.
"""

import socket
import ssl
from typing import Any
from urllib.parse import urlsplit

import urllib3
from kubernetes.client import ApiClient, Configuration
from kubernetes.stream import ws_client
from urllib3.connection import HTTPSConnection
from urllib3.connectionpool import HTTPSConnectionPool
from urllib3.exceptions import NewConnectionError
from urllib3.util.retry import Retry
from websocket import WebSocket, WebSocketException

from kubeiq.core import addresses, public_https
from kubeiq.core.hosted import NotPublicAddressError

CONNECT_SECONDS = 10.0
_WHAT = "The cluster's API server"
_AGENT = "Connect this cluster with the Agent instead"


def checked_addresses(host: str, port: int) -> list[addresses.IPAddress]:
    """Where ``host`` leads now. Raises unless every one of its addresses is public."""
    try:
        found = addresses.resolve(f"https://{host}:{port}")
    except (OSError, ValueError):
        raise NotPublicAddressError(f"{_WHAT} could not be found") from None
    if not found or not all(public_https.is_public(a) for a in found):
        raise NotPublicAddressError(
            f"{_WHAT} is not on the public internet, so KubeiQ Cloud cannot reach it"
        )
    return list(dict.fromkeys(found))


def connect_checked(host: str, port: int, timeout: float | None) -> socket.socket:
    """A TCP connection to one of the addresses ``host`` has now, all checked. The connection
    keeps ``timeout`` (None: it waits as long as the caller lets it)."""
    last: OSError | None = None
    for address in checked_addresses(host, port):
        try:
            sock = socket.create_connection((str(address), port), timeout or CONNECT_SECONDS)
        except OSError as exc:
            last = exc
            continue
        sock.settimeout(timeout)
        return sock
    raise last or OSError("no address")


def check_configuration(configuration: Configuration) -> None:
    """What a kubeconfig may ask for on KubeiQ Cloud. Raises ``NotPublicAddressError``."""
    parts = urlsplit(configuration.host or "")
    if parts.scheme != "https" or not parts.hostname:
        raise NotPublicAddressError(f"{_WHAT} must have an https:// address")
    if parts.username or parts.password:
        raise NotPublicAddressError(f"{_WHAT} must not have a user name in its address")
    if not configuration.verify_ssl or configuration.assert_hostname is False:
        raise NotPublicAddressError(
            "KubeiQ Cloud always checks the cluster's certificate: remove "
            "insecure-skip-tls-verify and give the cluster's CA"
        )
    if configuration.tls_server_name:
        raise NotPublicAddressError(
            "KubeiQ Cloud checks the certificate against the address itself: remove tls-server-name"
        )
    checked_addresses(parts.hostname, parts.port or 443)


class _Connection(HTTPSConnection):
    """Looks the name up itself, checks it, and connects to what it checked."""

    def _new_conn(self) -> socket.socket:
        try:
            sock = connect_checked(self._dns_host, self.port, self.timeout)
        except NotPublicAddressError as exc:
            raise NewConnectionError(self, str(exc)) from exc
        except OSError as exc:
            raise NewConnectionError(self, f"Failed to establish a new connection: {exc}") from exc
        for option in self.socket_options or ():
            sock.setsockopt(*option)
        return sock


class _Pool(HTTPSConnectionPool):
    ConnectionCls = _Connection


class PublicOnlyPoolManager(urllib3.PoolManager):
    """HTTPS to public addresses, and a redirect is an answer, not a new place to go."""

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        # No "http" entry and no proxy: there is no other way out of this manager.
        self.pool_classes_by_scheme = {"https": _Pool}

    def urlopen(  # type: ignore[override]
        self, method: str, url: str, redirect: bool = True, **kw: Any
    ) -> urllib3.BaseHTTPResponse:
        if urlsplit(url).scheme != "https":
            raise urllib3.exceptions.LocationValueError(f"{_WHAT} must have an https:// address")
        return super().urlopen(method, url, redirect=False, **kw)


class NoRedirectPoolManager(urllib3.PoolManager):
    """Any address, but a redirect is an answer. For clients whose replies somebody else writes."""

    def urlopen(  # type: ignore[override]
        self, method: str, url: str, redirect: bool = True, **kw: Any
    ) -> urllib3.BaseHTTPResponse:
        return super().urlopen(method, url, redirect=False, **kw)


def no_redirects(configuration: Configuration) -> ApiClient:
    """A client that never follows a redirect, on requests or on WebSockets, hosted or not.

    For clusters behind the Agent: the reply is whatever the agent sends back, and the agent runs
    in somebody's cluster. A ``302`` to an address near KubeiQ would otherwise be fetched from
    here and returned as the "cluster's" answer. No cluster needs to redirect its client."""
    configuration.retries = Retry(total=3, redirect=0, raise_on_redirect=False)
    configuration.no_redirects = True  # read by _websocket below
    client = ApiClient(configuration)
    rest = client.rest_client
    old = rest.pool_manager
    rest.pool_manager = NoRedirectPoolManager(**old.connection_pool_kw)
    old.clear()
    return client


def _plain_websocket(url: str, header: list[str]) -> Any:
    """To KubeiQ's own agent gateway (plain, on this machine), without following redirects."""
    if not url.startswith("ws://"):
        raise WebSocketException("Only the agent gateway is reached this way")
    websocket = WebSocket(skip_utf8_validation=False)
    try:
        websocket.connect(url, header=header, redirect_limit=0)  # type: ignore[no-untyped-call]
        if websocket.getstatus() != 101:  # the library takes a redirect for a success
            raise WebSocketException(f"The cluster answered {websocket.getstatus()}")
    except BaseException:
        websocket.close()
        raise
    return websocket


def harden(configuration: Configuration) -> ApiClient:
    """The client for a cluster on KubeiQ Cloud. Raises ``NotPublicAddressError``."""
    check_configuration(configuration)
    configuration.proxy = None  # nothing in a file may send the call through a proxy
    configuration.proxy_headers = None
    configuration.no_proxy = None
    configuration.retries = Retry(total=3, redirect=0, raise_on_redirect=False)
    configuration.public_only = True  # read by _websocket below
    client = ApiClient(configuration)
    rest = client.rest_client
    old = rest.pool_manager
    rest.pool_manager = PublicOnlyPoolManager(**old.connection_pool_kw)
    old.clear()
    return client


def _tls(configuration: Configuration) -> ssl.SSLContext:
    context = ssl.create_default_context(cafile=configuration.ssl_ca_cert or None)
    if configuration.cert_file:
        context.load_cert_chain(configuration.cert_file, configuration.key_file)
    return context


def _websocket(configuration: Configuration, url: str, headers: Any = None) -> Any:
    """``kubernetes.stream`` opens exec sessions with this. For a hardened client the socket is
    ours: checked address, checked certificate, and a redirect ends the attempt (the library
    would follow three and look each name up itself)."""
    public_only = getattr(configuration, "public_only", False)
    if not public_only and not getattr(configuration, "no_redirects", False):
        return _library_websocket(configuration, url, headers)  # type: ignore[no-untyped-call]
    header = []
    if headers and "authorization" in headers:
        header.append(f"authorization: {headers['authorization']}")
    protocols = (headers or {}).get("sec-websocket-protocol") or (
        f"{ws_client.V5_CHANNEL_PROTOCOL},{ws_client.V4_CHANNEL_PROTOCOL}"
    )
    header.append(f"sec-websocket-protocol: {protocols}")
    if not public_only:
        return _plain_websocket(url, header)
    parts = urlsplit(url)
    if parts.scheme != "wss" or not parts.hostname:
        raise NotPublicAddressError(f"{_WHAT} must have an https:// address")
    port = parts.port or 443
    raw = connect_checked(parts.hostname, port, CONNECT_SECONDS)
    try:
        secure = _tls(configuration).wrap_socket(raw, server_hostname=parts.hostname)
        secure.settimeout(None)
        websocket = WebSocket(skip_utf8_validation=False)
        websocket.connect(  # type: ignore[no-untyped-call]
            url, header=header, socket=secure, redirect_limit=0
        )
        if websocket.getstatus() != 101:  # the library takes a redirect for a success
            raise WebSocketException(f"The cluster answered {websocket.getstatus()}")
    except BaseException:
        raw.close()
        raise
    return websocket


_library_websocket = ws_client.create_websocket
ws_client.create_websocket = _websocket
