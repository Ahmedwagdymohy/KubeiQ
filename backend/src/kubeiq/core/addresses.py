"""Where an address someone typed really leads, before the server calls it.

Two callers with different rules: alert webhooks go to public services
(``notifications/channels.py``), AI endpoints are often on this machine or network
(``settings/ai.py``, ADR 0026).
"""

import ipaddress
import socket
from urllib.parse import urlsplit

IPAddress = ipaddress.IPv4Address | ipaddress.IPv6Address

# Cloud metadata services outside the link-local range: AWS over IPv6, Alibaba, Azure's host.
_METADATA = {ipaddress.ip_address(a) for a in ("fd00:ec2::254", "100.100.100.200", "168.63.129.16")}


def resolve(url: str) -> list[IPAddress]:
    """Every IP the URL's host has now. ``OSError`` when it has none. Blocks on DNS."""
    parts = urlsplit(url)
    port = parts.port or (80 if parts.scheme == "http" else 443)
    infos = socket.getaddrinfo(parts.hostname, port, type=socket.SOCK_STREAM)
    found: list[IPAddress] = []
    for info in infos:
        address = ipaddress.ip_address(str(info[4][0]).split("%")[0])
        if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped:
            address = address.ipv4_mapped
        found.append(address)
    return found


def is_metadata(address: IPAddress) -> bool:
    """A cloud's metadata service hands out the machine's own credentials."""
    return address.is_link_local or address in _METADATA
