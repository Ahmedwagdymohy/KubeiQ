"""Delivering one event to the customer's receiver: HTTPS, signed, bounded."""

import hashlib
import hmac
import ssl
import time
from urllib.parse import urlsplit

from kubeiq.core import addresses, public_https
from kubeiq.notifications.channels import SendError, check_address

TIMEOUT = 10
SIGNATURE = "X-KubeiQ-Signature"  # the header alert webhooks use


def checked(url: str) -> addresses.IPAddress:
    """Where the receiver is, after the checks alert webhooks get. Blocks on DNS."""
    try:
        parts = urlsplit(url)
        _ = parts.port
    except ValueError as exc:
        raise SendError("This is not a valid address") from exc
    if parts.scheme != "https" or not parts.hostname or not url.isascii() or " " in url:
        raise SendError("The address must start with https://")
    if parts.username or parts.password:
        raise SendError("Leave the user name and password out of the address")
    try:
        found = check_address(url)
    except UnicodeError as exc:
        raise SendError("This is not a valid address") from exc
    if not found:
        raise SendError(f"Could not find {parts.hostname}")
    return found[0]


def sign(secret: str, body: bytes) -> str:
    return f"sha256={hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()}"


def send(url: str, secret: str, body: bytes) -> None:
    """Blocks: call it from a thread. ``SendError`` says in plain words why it did not arrive."""
    deadline = time.monotonic() + TIMEOUT
    address = checked(url)
    headers = {"Content-Type": "application/json", SIGNATURE: sign(secret, body)}
    try:
        # To the very address that was checked: the name could lead elsewhere a moment later.
        status = public_https.post(url, address, headers, body, deadline=deadline)
    except public_https.FetchError as exc:
        if isinstance(exc.__cause__, ssl.SSLCertVerificationError):
            raise SendError("The receiver's certificate is not trusted") from exc
        if "too long" in str(exc):
            raise SendError(f"The receiver took longer than {TIMEOUT} seconds") from exc
        raise SendError("Could not connect to the receiver") from exc
    if 300 <= status < 400:
        raise SendError("The address redirects elsewhere. Use the final address")
    if not 200 <= status < 300:
        raise SendError(f"The receiver answered {status}")
