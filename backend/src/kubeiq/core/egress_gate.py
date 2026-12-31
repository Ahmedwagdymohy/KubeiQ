"""The only way out for a program KubeiQ Cloud starts (the security scanners), ADR 0085.

A scanner pulls images from wherever the customer's cluster says: the registry host, the place
its sign-in sends the scanner next, and every redirect to a blob are the customer's choice.
KubeiQ cannot check where another program connects, so in hosted mode the program is given a
proxy, this one, and nothing else: ``HTTPS_PROXY`` in its environment.

The gate takes ``CONNECT name:443`` only. It looks the name up, refuses it unless every address
is public, connects to the address it checked and passes bytes. TLS stays between the program
and the registry, so the gate sees no content and no password.

A program that ignored its proxy setting would not pass here at all, which is why the hosting
network drops private addresses as well (``deploy/cloud``).
"""

import select
import socket
import socketserver
import threading
from types import TracebackType
from typing import Self

from kubeiq.core import addresses, public_https

PORT = 443
CONNECT_SECONDS = 10.0
IDLE_SECONDS = 120.0
_CHUNK = 64 * 1024
_MAX_HEAD = 8192


def _where(target: str) -> list[addresses.IPAddress]:
    """The checked addresses of ``name:443``. Empty when it may not be reached."""
    host, _, port = target.rpartition(":")
    host = host.strip("[]").lower()
    if not host or port != str(PORT):
        return []
    try:
        found = addresses.resolve(f"https://{host}")
    except (OSError, ValueError):
        return []
    if not found or not all(public_https.is_public(a) for a in found):
        return []
    return list(dict.fromkeys(found))


def _connect(found: list[addresses.IPAddress]) -> socket.socket | None:
    for address in found:
        try:
            return socket.create_connection((str(address), PORT), CONNECT_SECONDS)
        except OSError:
            continue
    return None


class _Handler(socketserver.BaseRequestHandler):
    server: "_Server"

    def handle(self) -> None:
        client: socket.socket = self.request
        client.settimeout(CONNECT_SECONDS)
        try:
            head = b""
            while b"\r\n\r\n" not in head and len(head) < _MAX_HEAD:
                chunk = client.recv(4096)
                if not chunk:
                    return
                head += chunk
            words = head.split(b"\r\n", 1)[0].decode("latin-1").split()
            if len(words) != 3 or words[0].upper() != "CONNECT":
                self._refuse(client, words[1] if len(words) > 1 else "?")
                return
            found = _where(words[1])
            if not found:
                self._refuse(client, words[1])
                return
            upstream = _connect(found)
            if upstream is None:
                client.sendall(b"HTTP/1.1 502 Bad Gateway\r\nContent-Length: 0\r\n\r\n")
                return
            with upstream:
                client.sendall(b"HTTP/1.1 200 Connection established\r\n\r\n")
                rest = head.split(b"\r\n\r\n", 1)[1]
                if rest:
                    upstream.sendall(rest)
                self._relay(client, upstream)
        except OSError:
            return

    def _refuse(self, client: socket.socket, target: str) -> None:
        self.server.gate.note(target)
        client.sendall(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")

    @staticmethod
    def _relay(a: socket.socket, b: socket.socket) -> None:
        a.settimeout(None)
        b.settimeout(None)
        while True:
            ready, _, _ = select.select([a, b], [], [], IDLE_SECONDS)
            if not ready:
                return
            for source in ready:
                data = source.recv(_CHUNK)
                if not data:
                    return
                (b if source is a else a).sendall(data)


class _Server(socketserver.ThreadingTCPServer):
    daemon_threads = True
    allow_reuse_address = True
    gate: "EgressGate"


class EgressGate:
    """``with EgressGate() as gate``: give ``gate.environment()`` to the program."""

    def __init__(self) -> None:
        self._server: _Server | None = None
        self._lock = threading.Lock()
        self.refused: set[str] = set()

    def __enter__(self) -> Self:
        server = _Server(("127.0.0.1", 0), _Handler)
        server.gate = self
        self._server = server
        threading.Thread(target=server.serve_forever, name="egress-gate", daemon=True).start()
        return self

    def __exit__(
        self,
        kind: type[BaseException] | None,
        value: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()

    @property
    def address(self) -> str:
        if self._server is None:
            raise RuntimeError("the gate is not open")
        return f"http://127.0.0.1:{self._server.server_address[1]}"

    def note(self, target: str) -> None:
        with self._lock:
            if len(self.refused) < 50:
                self.refused.add(target.rpartition(":")[0][:120] or target[:120])

    def environment(self) -> dict[str, str]:
        """Every spelling programs read. Loopback stays direct: the scanners reach the cluster
        through KubeiQ's own read-only proxy on this machine."""
        through = {name: self.address for name in ("HTTPS_PROXY", "https_proxy", "ALL_PROXY")}
        # Plain HTTP has no CONNECT: sent here it is refused, which is the point.
        through |= {name: self.address for name in ("HTTP_PROXY", "http_proxy", "all_proxy")}
        return through | {"NO_PROXY": "127.0.0.1,localhost", "no_proxy": "127.0.0.1,localhost"}
