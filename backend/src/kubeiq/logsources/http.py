"""One HTTP request to a log store an admin named (ADR 0056).

Log stores are usually inside the network, so private addresses and this machine are allowed,
as for AI endpoints (ADR 0026), unless ``KUBEIQ_ALLOW_PRIVATE_SOURCES`` is false: then only
public addresses are called and the text of a refusal is dropped. Cloud metadata services never
are. ``core.addresses.check_source_address`` makes that decision. The connection goes to the
very address that was checked: looking the name up again to connect would let its owner answer
differently the second time. Redirects are never followed, so the credentials reach only the
host they were saved for. Every request has one deadline for all of it and a cap on the answer.
Blocks: call it from a thread.
"""

import http.client
import socket
import ssl
import threading
import time
from dataclasses import dataclass
from urllib.parse import SplitResult, urlsplit

from kubeiq.core import addresses

MAX_URL = 2000
_CHUNK = 64 * 1024


class SourceError(Exception):
    """The log store gave no answer that can be used. The text is ready to show."""


@dataclass(frozen=True)
class Answer:
    status: int
    body: bytes


def parse(url: str) -> SplitResult:
    """The address split up, or ``SourceError`` saying what is wrong with it."""
    try:
        parts = urlsplit(url)
        parts.port  # noqa: B018 - raises for a port that is not a number
    except ValueError:
        raise SourceError("The address is not valid") from None
    if len(url) > MAX_URL or not url.isascii() or any(c.isspace() for c in url):
        raise SourceError("The address is not valid")
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise SourceError("The address must start with https:// or http://")
    if parts.username or parts.password:
        raise SourceError("Put the username and password in their own fields, not in the address")
    if parts.query or parts.fragment:
        raise SourceError("The address must end at the host or a path, without ? or #")
    return parts


def origin(url: str) -> tuple[str, str, int]:
    """What credentials belong to: scheme, host and port."""
    parts = parse(url)
    return parts.scheme, (parts.hostname or "").lower(), parts.port or _default_port(parts.scheme)


def _default_port(scheme: str) -> int:
    return 443 if scheme == "https" else 80


def check(url: str) -> addresses.IPAddress:
    """The address to connect to. Refuses what no log store can be at, and what this install
    does not call (``core.addresses.check_source_address`` decides). Blocks on DNS."""
    parse(url)
    try:
        return addresses.check_source_address(url, "A log store")[0]
    except ValueError as exc:  # AddressError; its text is ready to show
        raise SourceError(str(exc)) from None


class _Pinned(http.client.HTTPConnection):
    """Connects to one address; with TLS the certificate must still be for the name."""

    def __init__(
        self, host: str, port: int, address: str, timeout: float, tls: ssl.SSLContext | None
    ) -> None:
        super().__init__(host, port, timeout=timeout)
        self.default_port = 443 if tls else 80
        self._address = address
        self._tls = tls
        self._over = False

    def connect(self) -> None:
        self.sock = socket.create_connection((self._address, self.port), self.timeout)
        if self._over:
            raise TimeoutError
        if self._tls is not None:
            self.sock = self._tls.wrap_socket(self.sock, server_hostname=self.host)

    def cut(self) -> None:
        """From another thread: whatever is waiting on the socket stops waiting."""
        self._over = True
        if self.sock is not None:
            try:
                socket.socket.shutdown(self.sock, socket.SHUT_RDWR)
            except OSError:
                pass


def _tls(ca_cert: str | None) -> ssl.SSLContext:
    try:
        return ssl.create_default_context(cadata=ca_cert or None)
    except ssl.SSLError:
        raise SourceError("The CA certificate is not a valid PEM certificate") from None


def call(
    method: str,
    base: str,
    path: str,
    headers: dict[str, str],
    body: bytes | None = None,
    *,
    ca_cert: str | None = None,
    seconds: float,
    max_bytes: int,
) -> Answer:
    """Send one request to ``path`` (with its query) under the source's address ``base``, which
    is checked here, and read at most ``max_bytes`` of the answer."""
    address = check(base)
    parts = urlsplit(base)
    host = parts.hostname or ""
    secure = parts.scheme == "https"
    port = parts.port or _default_port(parts.scheme)
    path = parts.path.rstrip("/") + path
    deadline = time.monotonic() + seconds
    connection = _Pinned(host, port, str(address), seconds, _tls(ca_cert) if secure else None)
    timer = threading.Timer(seconds, connection.cut)
    timer.daemon = True
    timer.start()
    try:
        connection.request(method, path, body, headers={"User-Agent": "KubeiQ", **headers})
        response = connection.getresponse()
        data = bytearray()
        while chunk := response.read1(_CHUNK):
            data += chunk
            if len(data) > max_bytes:
                raise SourceError("Its answer is too large")
        if time.monotonic() >= deadline:
            raise SourceError("It took too long to answer")
        if response.status != 200 and not addresses.private_sources_allowed():
            # What a refusal says is shown to whoever tests the source. Not on an install that
            # stands in somebody else's network.
            data.clear()
        return Answer(response.status, bytes(data))
    except ssl.SSLCertVerificationError:
        raise SourceError(
            "Its certificate is not trusted. Add the CA certificate that signed it"
        ) from None
    except (OSError, http.client.HTTPException, ValueError) as exc:
        if time.monotonic() >= deadline or isinstance(exc, TimeoutError):
            raise SourceError("It took too long to answer") from None
        if isinstance(exc, ssl.SSLError):
            raise SourceError(
                "It does not speak HTTPS on this port. Check http:// or https://"
            ) from None
        raise SourceError("It could not be reached. Check the address and the port") from None
    finally:
        timer.cancel()
        connection.close()
