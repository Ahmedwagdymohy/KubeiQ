"""An HTTPS request to a host that somebody else named: small answers, bounded in time.

The host comes from a cluster or from another server's answer, so it is not trusted. It must be a
public address, and the connection goes to the very address that was checked: looking the name up
again to connect would let its owner answer differently the second time. Redirects are returned,
never followed. Blocks: call it from a thread.

``get`` checks the address itself. ``post`` and ``send`` take one that their caller checked,
because a receiver an admin typed may be on a private network
(``notifications/channels.check_address``, ``git/http.py``).
"""

import http.client
import ipaddress
import re
import socket
import ssl
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from email.message import Message
from urllib.parse import urlsplit

from kubeiq.core import addresses

PORT = 443
MAX_URL = 4096
_HOST = re.compile(r"(?=.{4,253}\Z)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z][a-z0-9-]{0,62}")
_NAT64 = ipaddress.ip_network("64:ff9b::/96")
# The one list of what is not public (``addresses.is_public`` asks here too), whatever the
# standard library says of them in this Python version: protocol
# assignments, benchmarking, the old 6to4 relays, and site-local IPv6.
_NEVER = tuple(
    ipaddress.ip_network(n)
    for n in (
        "192.0.0.0/24",
        "198.18.0.0/15",
        "192.88.99.0/24",
        "100.64.0.0/10",
        "fec0::/10",
        "64:ff9b:1::/48",  # NAT64 inside one network
    )
)
_CHUNK = 64 * 1024


class FetchError(Exception):
    """No answer that can be used. The text is safe to show."""


class NotPublicError(FetchError):
    """The address is not one on the public internet, or not HTTPS on its usual port."""


@dataclass(frozen=True)
class Answer:
    status: int
    headers: Message
    body: bytes


def is_public(address: addresses.IPAddress) -> bool:
    """On the public internet, also after unpacking an IPv4 address hidden in an IPv6 one."""
    if isinstance(address, ipaddress.IPv6Address):
        inner = address.ipv4_mapped or address.sixtofour
        if address.teredo:
            return False
        if address in _NAT64:
            inner = ipaddress.IPv4Address(int(address) & 0xFFFFFFFF)
        if inner is not None:
            return is_public(inner)
    if addresses.is_metadata(address) or address.is_multicast or address.is_reserved:
        return False
    if any(address.version == net.version and address in net for net in _NEVER):
        return False
    return address.is_global


def is_host(name: str) -> bool:
    """A full DNS name. Never an IP address, ``localhost`` or a name without a dot."""
    return _HOST.fullmatch(name) is not None


def _checked(url: str) -> tuple[str, str, addresses.IPAddress]:
    """(host, path with query, the address to connect to)."""
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError as exc:
        raise NotPublicError("not a valid address") from exc
    host = (parts.hostname or "").lower()
    if len(url) > MAX_URL or not url.isascii() or not is_host(host):
        raise NotPublicError("not a valid address")
    if parts.scheme != "https" or port not in (None, PORT) or parts.username or parts.password:
        raise NotPublicError("not a plain HTTPS address")
    try:
        found = addresses.resolve(f"https://{host}")
    except (OSError, UnicodeError) as exc:
        raise FetchError("its name could not be resolved") from exc
    if not found or not all(is_public(a) for a in found):
        raise NotPublicError("not a public address")
    path = parts.path or "/"
    return host, f"{path}?{parts.query}" if parts.query else path, found[0]


def _connect(address: str, port: int, timeout: float) -> socket.socket:
    return socket.create_connection((address, port), timeout)


class _Pinned(http.client.HTTPSConnection):
    """Connects to one address and still asks the certificate to be for the name."""

    def __init__(self, host: str, port: int, address: str, timeout: float) -> None:
        self._tls = ssl.create_default_context()
        super().__init__(host, port, timeout=timeout, context=self._tls)
        self._address = address
        self._over = False

    def connect(self) -> None:
        raw = _connect(self._address, self.port, float(self.timeout or 1))
        self.sock = self._tls.wrap_socket(
            raw, server_hostname=self.host, do_handshake_on_connect=False
        )
        if self._over:
            raise TimeoutError
        self.sock.do_handshake()

    def cut(self) -> None:
        """From another thread: whatever is waiting on the socket stops waiting."""
        self._over = True
        if self.sock is not None:
            try:
                socket.socket.shutdown(self.sock, socket.SHUT_RDWR)
            except OSError:
                pass


@contextmanager
def _exchange(
    method: str,
    host: str,
    port: int,
    path: str,
    address: addresses.IPAddress,
    headers: dict[str, str],
    body: bytes | None = None,
    *,
    deadline: float,
) -> Iterator[http.client.HTTPResponse]:
    """One request, cut off at ``deadline``, a ``time.monotonic()`` value for all of it. A socket
    timeout alone would let a server send one byte at a time for ever."""
    left = deadline - time.monotonic()
    if left <= 0:
        raise FetchError("it took too long")
    connection = _Pinned(host, port, str(address), left)
    timer = threading.Timer(left, connection.cut)
    timer.daemon = True
    timer.start()
    try:
        connection.request(method, path, body, headers={"User-Agent": "KubeiQ", **headers})
        yield connection.getresponse()
    except (OSError, http.client.HTTPException, ValueError) as exc:
        late = time.monotonic() >= deadline or isinstance(exc, TimeoutError)
        raise FetchError("it took too long" if late else "it could not be reached") from exc
    finally:
        timer.cancel()
        connection.close()


def get(url: str, headers: dict[str, str], *, deadline: float, max_bytes: int) -> Answer:
    host, path, address = _checked(url)
    with _exchange("GET", host, PORT, path, address, headers, deadline=deadline) as response:
        body = bytearray()
        while chunk := response.read1(_CHUNK):
            body += chunk
            if len(body) > max_bytes:
                raise FetchError("its answer is too large")
        if time.monotonic() >= deadline:
            raise FetchError("it took too long")
        return Answer(response.status, response.headers, bytes(body))


def post(
    url: str,
    address: addresses.IPAddress,
    headers: dict[str, str],
    body: bytes,
    *,
    deadline: float,
) -> int:
    """The status of the answer; its body is not read. ``address`` is where ``url`` leads, checked
    by the caller."""
    parts = urlsplit(url)
    if parts.scheme != "https" or not parts.hostname:
        raise NotPublicError("not an HTTPS address")
    path = f"{parts.path or '/'}?{parts.query}" if parts.query else parts.path or "/"
    port = parts.port or PORT
    with _exchange(
        "POST", parts.hostname, port, path, address, headers, body, deadline=deadline
    ) as response:
        return response.status


def send(
    method: str,
    url: str,
    address: addresses.IPAddress,
    headers: dict[str, str],
    body: bytes | None = None,
    *,
    deadline: float,
    max_bytes: int,
) -> Answer:
    """Any request with its answer read, to an address its caller checked. HTTPS only."""
    parts = urlsplit(url)
    if parts.scheme != "https" or not parts.hostname or parts.username or parts.password:
        raise NotPublicError("not an HTTPS address")
    if len(url) > MAX_URL or not url.isascii():
        raise NotPublicError("not a valid address")
    path = f"{parts.path or '/'}?{parts.query}" if parts.query else parts.path or "/"
    port = parts.port or PORT
    with _exchange(
        method, parts.hostname, port, path, address, headers, body, deadline=deadline
    ) as response:
        data = bytearray()
        while chunk := response.read1(_CHUNK):
            data += chunk
            if len(data) > max_bytes:
                raise FetchError("its answer is too large")
        if time.monotonic() >= deadline:
            raise FetchError("it took too long")
        return Answer(response.status, response.headers, bytes(data))
