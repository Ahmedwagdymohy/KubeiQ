"""Hosted mode: this KubeiQ runs on our servers for one customer (``KUBEIQ_HOSTED``, ADR 0085).

On a customer's own server, an address an admin types may be inside their network: that is where
their clusters, models and identity providers live. On ours, the network around KubeiQ belongs to
us and to other customers, so everything KubeiQ calls must be on the public internet, and the
ways to connect a cluster that use this machine (its kubeconfig, its cloud identity) are closed.

The checks here look a name up before the call. The library that makes the call looks it up
again, so a name that answers differently the second time is not stopped here: the hosting
network blocks private addresses as well (``deploy/cloud``), and both must be in place.
"""

from urllib.parse import urlsplit

from fastapi import HTTPException, status

from kubeiq.core import addresses, public_https
from kubeiq.core.config import get_settings

NOT_HERE = "This is not available on KubeiQ Cloud"


class NotPublicAddressError(ValueError):
    """The address is not on the public internet. The text is safe to show."""


def is_hosted() -> bool:
    return get_settings().hosted


def check_public(address: str, what: str = "This address") -> None:
    """In hosted mode, refuse a URL or a host that does not lead to the public internet.
    Does nothing otherwise. Blocks on DNS: call it from a thread, or once when saving."""
    if not is_hosted():
        return
    url = address if "://" in address else f"https://{address}"
    try:
        host = urlsplit(url).hostname
        found = addresses.resolve(url) if host else []
    except (OSError, ValueError):
        raise NotPublicAddressError(f"{what} could not be found") from None
    if not found or not all(public_https.is_public(a) for a in found):
        raise NotPublicAddressError(
            f"{what} is not on the public internet, so KubeiQ Cloud cannot reach it"
        )


def self_hosted_only() -> None:
    """A route dependency: what uses this machine's own files or identity is closed when hosted."""
    if is_hosted():
        raise HTTPException(status.HTTP_403_FORBIDDEN, NOT_HERE)
