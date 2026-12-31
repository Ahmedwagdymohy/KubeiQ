"""Where an address someone typed really leads, before the server calls it.

Callers with different rules: alert webhooks go to public services
(``notifications/channels.py``), AI endpoints are often on this machine or network
(``settings/ai.py``, ADR 0026), and sources of evidence an admin adds (metrics) follow
``may_call``: the install's own network unless ``KUBEIQ_ALLOW_PRIVATE_SOURCES`` is off.
"""

import ipaddress
import socket
from urllib.parse import urlsplit

from kubeiq.core.config import get_settings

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


class NotAllowedError(ValueError):
    """The address leads somewhere this install may not call. The message is for a person."""


def may_call(url: str) -> list[IPAddress]:
    """May this install call this address? Returns the IPs that were checked, so the caller
    connects to one of those and not to whatever the name says a moment later.

    Never: cloud metadata, multicast, unspecified (0.0.0.0) and reserved addresses.
    With ``KUBEIQ_ALLOW_PRIVATE_SOURCES`` off (KubeiQ Cloud): no loopback or private network
    either, which is the host's own. Raises ``NotAllowedError``; ``OSError`` when the name has
    no address. Blocks on DNS.
    """
    host = urlsplit(url).hostname or ""
    found = resolve(url)
    private_ok = get_settings().allow_private_sources
    for address in found:
        never = is_metadata(address) or address.is_multicast or address.is_unspecified
        never = never or (address.is_reserved and not address.is_private)
        inside = address.is_loopback or address.is_private
        if never or (inside and not private_ok):
            raise NotAllowedError(f"{host} is not an address this KubeiQ may call")
    if not found:
        raise NotAllowedError(f"{host} is not an address this KubeiQ may call")
    return found
