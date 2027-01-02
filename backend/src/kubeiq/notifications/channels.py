"""Sending a message to Slack, Microsoft Teams, Discord, Telegram, a webhook or email."""

import hashlib
import hmac
import json
import smtplib
import ssl
import time
import urllib.error
import urllib.request
from email.message import EmailMessage
from typing import Any
from urllib.parse import urlsplit

from kubeiq.core import addresses, hosted, public_https
from kubeiq.core.config import get_settings
from kubeiq.notifications.models import Alert

TIMEOUT = 10


class SendError(RuntimeError):
    pass


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """A webhook that redirects could be pointed at an internal address after the check."""

    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None


_opener = urllib.request.build_opener(_NoRedirect)


def check_address(url: str) -> list[addresses.IPAddress]:
    """Refuse addresses a notification has no business reaching. Returns the ones it checked.

    Link-local (cloud metadata), loopback and unspecified addresses are always refused.
    Private networks are refused unless ``KUBEIQ_ALLOW_PRIVATE_WEBHOOKS`` is on, for teams
    whose chat or webhook receiver is inside their own network.
    """
    parts = urlsplit(url)
    if parts.scheme not in ("https", "http") or not parts.hostname:
        raise SendError("The address must start with https://")
    try:
        found = addresses.resolve(url)
    except OSError as exc:
        raise SendError(f"Could not find {parts.hostname}") from exc
    if get_settings().hosted:
        # KubeiQ Cloud: "not private" is not enough. Shared address space and the like are
        # somebody's inside too, and plain HTTP has no certificate to say who answered.
        if parts.scheme != "https" or not all(public_https.is_public(a) for a in found):
            raise SendError(
                f"{parts.hostname} is not an HTTPS address on the public internet, so KubeiQ "
                "Cloud cannot send there"
            )
        return found
    allow_private = get_settings().allow_private_webhooks
    for address in found:
        never = addresses.is_metadata(address) or address.is_loopback or address.is_unspecified
        never = never or address.is_multicast or address.is_reserved
        if never or (address.is_private and not allow_private):
            raise SendError(
                f"{parts.hostname} is an internal address. Notifications go to public services; "
                "set KUBEIQ_ALLOW_PRIVATE_WEBHOOKS=true to allow your own network"
            )
    return found


def _post(url: str, payload: dict[str, Any], headers: dict[str, str] | None = None) -> None:
    found = check_address(url)
    body = json.dumps(payload).encode()
    if get_settings().hosted:
        _post_pinned(url, found[0], body, headers)
        return
    request = urllib.request.Request(  # noqa: S310 - the scheme is checked above
        url,
        data=body,
        method="POST",
        headers={"Content-Type": "application/json", **(headers or {})},
    )
    try:
        with _opener.open(request, timeout=TIMEOUT) as response:
            if response.status >= 300:
                raise SendError(f"The service answered {response.status}")
    except SendError:
        raise
    except urllib.error.HTTPError as exc:
        if 300 <= exc.code < 400:
            raise SendError("The address redirects elsewhere. Use the final address") from exc
        raise SendError(f"The service answered {exc.code}") from exc
    except Exception as exc:
        raise SendError(f"Could not reach the service: {type(exc).__name__}") from exc


def _post_pinned(
    url: str, address: addresses.IPAddress, body: bytes, headers: dict[str, str] | None
) -> None:
    """To the very address that was checked: looking the name up again to connect would let its
    owner answer differently the second time. Redirects are not followed."""
    try:
        status = public_https.post(
            url,
            address,
            {"Content-Type": "application/json", **(headers or {})},
            body,
            deadline=time.monotonic() + TIMEOUT,
        )
    except public_https.FetchError as exc:
        raise SendError(f"Could not reach the service: {exc}") from exc
    if 300 <= status < 400:
        raise SendError("The address redirects elsewhere. Use the final address")
    if status >= 300:
        raise SendError(f"The service answered {status}")


def _plain(alert: Alert) -> str:
    lines = [alert.title, alert.body]
    if alert.link:
        lines.append(alert.link)
    return "\n".join(line for line in lines if line)


def _slack(text: str) -> str:
    """Slack acts on ``<...>``: ``<!channel>`` pings everyone, ``<url|name>`` hides an address.
    Alerts repeat log lines and event messages, which anyone may write."""
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def send(kind: str, config: dict[str, Any], alert: Alert) -> None:
    """Deliver one alert. ``config`` holds decrypted values."""
    text = _plain(alert)
    if kind == "slack":
        blocks: list[dict[str, Any]] = [
            {
                "type": "section",
                "text": {"type": "mrkdwn", "text": _slack(f"*{alert.title}*\n{alert.body}")},
            }
        ]
        if alert.link:
            blocks.append(
                {
                    "type": "actions",
                    "elements": [
                        {
                            "type": "button",
                            "text": {"type": "plain_text", "text": "Open in KubeiQ"},
                            "url": alert.link,
                        }
                    ],
                }
            )
        _post(config["url"], {"text": _slack(text), "blocks": blocks})
    elif kind == "teams":
        _post(config["url"], {"text": text.replace("\n", "\n\n")})
    elif kind == "discord":
        # No mentions: a log line with @everyone in it must not ping anyone.
        _post(config["url"], {"content": text[:1900], "allowed_mentions": {"parse": []}})
    elif kind == "telegram":
        url = f"https://api.telegram.org/bot{config['token']}/sendMessage"
        _post(
            url,
            {"chat_id": config["chat_id"], "text": text[:4000], "disable_web_page_preview": True},
        )
    elif kind == "webhook":
        payload = alert.model_dump(mode="json")
        headers = {}
        if config.get("secret"):
            signature = hmac.new(
                str(config["secret"]).encode(), json.dumps(payload).encode(), hashlib.sha256
            )
            headers["X-KubeiQ-Signature"] = f"sha256={signature.hexdigest()}"
        _post(config["url"], payload, headers)
    elif kind == "email":
        _email(config, alert)
    else:
        raise SendError(f"Unknown channel type {kind}")


def _email(config: dict[str, Any], alert: Alert) -> None:
    message = EmailMessage()
    message["Subject"] = f"[KubeiQ] {alert.title}"
    message["From"] = config["sender"]
    recipients = [r.strip() for r in str(config["to"]).replace(";", ",").split(",") if r.strip()]
    message["To"] = ", ".join(recipients)
    message.set_content(_plain(alert))
    port = int(config.get("port") or 587)
    try:
        hosted.check_public(str(config["host"]), "The mail server")
    except hosted.NotPublicAddressError as exc:
        raise SendError(str(exc)) from None
    try:
        if port == 465:
            server: smtplib.SMTP = smtplib.SMTP_SSL(
                config["host"], port, timeout=TIMEOUT, context=ssl.create_default_context()
            )
        else:
            server = smtplib.SMTP(config["host"], port, timeout=TIMEOUT)
            if str(config.get("starttls", True)).lower() != "false":
                server.starttls(context=ssl.create_default_context())
        with server:
            if config.get("username"):
                server.login(config["username"], config.get("password") or "")
            server.send_message(message, to_addrs=recipients)
    except Exception as exc:
        raise SendError(f"Email failed: {type(exc).__name__}: {exc}"[:240]) from exc
