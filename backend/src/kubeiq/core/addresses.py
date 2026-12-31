"""Where an address someone typed really leads, before the server calls it.

Callers with different rules: alert webhooks go to public services
(``notifications/channels.py``), AI endpoints are often on this machine or network
(``settings/ai.py``, ADR 0026). Sources of evidence an admin adds follow one policy, decided
here: log stores and outside MCP servers (ADR 0055, ADR 0056) ask ``check_source_address``, a
metrics address asks ``may_call``. Both allow the install's own network unless
``private_sources_allowed`` says no, and both judge "public" by ``is_public``.
"""

import ipaddress
import socket
from urllib.parse import urlsplit

from kubeiq.core.config import get_settings

IPAddress = ipaddress.IPv4Address | ipaddress.IPv6Address

# Cloud metadata services outside the link-local range: AWS over IPv6, Alibaba, Azure's host.
_METADATA = {ipaddress.ip_address(a) for a in ("fd00:ec2::254", "100.100.100.200", "168.63.129.16")}


def is_public(address: IPAddress) -> bool:
    """On the public internet. The one list of what is not lives in ``core/public_https``."""
    from kubeiq.core import public_https  # it imports this module

    return public_https.is_public(address)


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


def _never_called(address: IPAddress) -> bool:
    """Not an address any source can be at, on any install."""
    never = is_metadata(address) or address.is_multicast or address.is_unspecified
    return never or (address.is_reserved and not address.is_private)


class AddressError(ValueError):
    """This install does not call the address. The text is KubeiQ's own and safe to show."""


class NotAllowedError(AddressError):
    """``may_call``'s refusal. The message is for a person."""


def private_sources_allowed() -> bool:
    """Whether sources an admin adds (log stores, MCP servers, a metrics address) may be inside
    the network around KubeiQ (``KUBEIQ_ALLOW_PRIVATE_SOURCES``). When they may not, what a
    target answered is not repeated to the person testing it either: it would describe a network
    that is not theirs.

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

    Cloud metadata, multicast, unspecified and reserved addresses are always refused. Private,
    loopback and link-local ones are refused when ``private_sources_allowed`` is false: with
    ``KUBEIQ_ALLOW_PRIVATE_SOURCES=false``, and always in hosted mode (``core/hosted.py``).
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
    if any(_never_called(a) for a in found):
        raise closed or AddressError(f"{host} is not an address {a_source} can be at")
    if closed:
        from kubeiq.core import hosted  # it imports this module

        try:
            hosted.check_public(address, what)  # does nothing on a customer's own server
        except hosted.NotPublicAddressError:
            raise closed from None  # the one answer, as above
        if not all(is_public(a) for a in found):
            raise closed
    return found


def may_call(url: str) -> list[IPAddress]:
    """May this install call this address? Returns the IPs that were checked, so the caller
    connects to one of those and not to whatever the name says a moment later.

    Never: cloud metadata, multicast, unspecified (0.0.0.0) and reserved addresses.
    When ``private_sources_allowed`` is false (``KUBEIQ_ALLOW_PRIVATE_SOURCES=false``, and always
    on KubeiQ Cloud): only addresses of the public internet (``is_public``), since everything
    else is the host's own or its network's, and a name that cannot be found is refused with the
    same words as one that leads inside.
    Raises ``NotAllowedError``; ``OSError`` when the name has no address and private sources
    are allowed. Blocks on DNS.
    """
    host = urlsplit(url).hostname or ""
    refused = NotAllowedError(f"{host} is not an address this KubeiQ may call")
    private_ok = private_sources_allowed()
    try:
        found = resolve(url)
    except (OSError, UnicodeError):
        if private_ok:
            raise
        raise refused from None
    # Not loopback or a private network, and none of the ranges in between either (carrier NAT
    # 100.64/10, 6to4 relays, ...), when only the public internet is called.
    if not found or any(_never_called(a) or not (private_ok or is_public(a)) for a in found):
        raise refused
    return found
