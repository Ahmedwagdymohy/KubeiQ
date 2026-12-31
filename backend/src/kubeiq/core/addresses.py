"""Where an address someone typed really leads, before the server calls it.

Callers with different rules: alert webhooks go to public services
(``notifications/channels.py``), AI endpoints are often on this machine or network
(``settings/ai.py``, ADR 0026). Log stores and outside MCP servers (ADR 0055, ADR 0056) ask
``check_source_address``: the one place that decides whether this install may call them.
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


class AddressError(ValueError):
    """This install does not call the address. The text is KubeiQ's own and safe to show."""


def private_sources_allowed() -> bool:
    """Whether log stores and MCP servers may be inside the network around KubeiQ
    (``KUBEIQ_ALLOW_PRIVATE_SOURCES``). When they may not, what a target answered is not
    repeated to the person testing it either: it would describe a network that is not theirs.

    Never on KubeiQ Cloud, whatever the setting says: the network around it is not the
    customer's (ADR 0085)."""
    from kubeiq.core import hosted  # it imports this module

    return get_settings().allow_private_sources and not hosted.is_hosted()


def check_source_address(address: str, what: str) -> list[IPAddress]:
    """May this install call this address? ``address`` is the URL of a source an admin named and
    ``what`` names it for the message ("A log store", "An MCP server").

    Returns every IP address the host has now, all of them checked: connect to the first of
    these, never to the name again, or its owner could answer differently the second time.
    ``AddressError`` (a ``ValueError``) says why not. Blocks on DNS: call it from a thread.

    Cloud metadata, multicast and unspecified addresses are always refused. Private, loopback and
    link-local ones are refused when ``KUBEIQ_ALLOW_PRIVATE_SOURCES`` is false, and always in
    hosted mode (``core/hosted.py``).
    """
    a_source = what[:1].lower() + what[1:]
    host = None
    try:
        host = urlsplit(address).hostname
        found = resolve(address) if host else []
    except (OSError, UnicodeError, ValueError):
        found = []
    # With public addresses only, one answer for a name that is not there, one that is inside
    # and one that is never called: the difference would describe the network around KubeiQ.
    closed = (
        None
        if private_sources_allowed()
        else AddressError(
            f"{host or 'This'} is not a public address, and this KubeiQ calls only public addresses"
        )
    )
    if not found:
        raise closed or AddressError(
            f"The name {host} could not be found" if host else "No such address"
        )
    if any(is_metadata(a) or a.is_multicast or a.is_unspecified for a in found):
        raise closed or AddressError(f"{host} is not an address {a_source} can be at")
    if closed:
        from kubeiq.core import hosted  # both import this module
        from kubeiq.core.public_https import is_public

        try:
            hosted.check_public(address, what)  # does nothing on a customer's own server
        except hosted.NotPublicAddressError:
            raise closed from None  # the one answer, as above
        if not all(is_public(a) for a in found):
            raise closed
    return found
