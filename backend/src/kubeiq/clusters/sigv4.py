"""AWS Signature Version 4, the part KubeiQ needs: signed headers and presigned URLs.

https://docs.aws.amazon.com/IAM/latest/UserGuide/reference_sigv-create-signed-request.html
Paths are signed as given: KubeiQ only calls paths made of names it validated.
"""

import hashlib
import hmac
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from urllib.parse import quote, urlsplit

ALGORITHM = "AWS4-HMAC-SHA256"
EMPTY_SHA256 = hashlib.sha256(b"").hexdigest()
NEVER = datetime.max.replace(tzinfo=UTC)


@dataclass(frozen=True)
class AwsCredentials:
    access_key: str
    secret_key: str = field(repr=False)
    token: str | None = field(default=None, repr=False)
    expires: datetime = NEVER


def query_string(params: Mapping[str, str]) -> str:
    """Encoded and sorted the way the signature needs it, so it can be sent as it is."""
    pairs = sorted((quote(k, safe="-_.~"), quote(v, safe="-_.~")) for k, v in params.items())
    return "&".join(f"{k}={v}" for k, v in pairs)


def signed_headers(
    credentials: AwsCredentials,
    *,
    method: str,
    url: str,
    region: str,
    service: str,
    now: datetime,
    headers: Mapping[str, str] | None = None,
    body: bytes = b"",
) -> dict[str, str]:
    """``headers`` plus what authenticates the request. ``url`` has a query from query_string."""
    signed = {**(headers or {}), "X-Amz-Date": _stamp(now)}
    if credentials.token:
        signed["X-Amz-Security-Token"] = credentials.token
    names, signature = _sign(
        credentials,
        method,
        url,
        signed,
        hashlib.sha256(body).hexdigest(),
        region,
        service,
        now,
    )
    scope = f"{credentials.access_key}/{_scope(region, service, now)}"
    signed["Authorization"] = (
        f"{ALGORITHM} Credential={scope}, SignedHeaders={names}, Signature={signature}"
    )
    return signed


def presigned_url(
    credentials: AwsCredentials,
    *,
    url: str,
    params: Mapping[str, str],
    region: str,
    service: str,
    now: datetime,
    expires: int,
    headers: Mapping[str, str] | None = None,
    payload_hash: str = EMPTY_SHA256,
) -> str:
    """A GET of ``url`` (without a query) that carries its own signature. ``headers`` are signed,
    so whoever sends the request must send them too."""
    headers = dict(headers or {})
    query = {
        **params,
        "X-Amz-Algorithm": ALGORITHM,
        "X-Amz-Credential": f"{credentials.access_key}/{_scope(region, service, now)}",
        "X-Amz-Date": _stamp(now),
        "X-Amz-Expires": str(expires),
        "X-Amz-SignedHeaders": ";".join(sorted(["host", *(h.lower() for h in headers)])),
    }
    if credentials.token:
        query["X-Amz-Security-Token"] = credentials.token
    full = f"{url}?{query_string(query)}"
    _, signature = _sign(credentials, "GET", full, headers, payload_hash, region, service, now)
    return f"{full}&X-Amz-Signature={signature}"


def _stamp(now: datetime) -> str:
    return now.astimezone(UTC).strftime("%Y%m%dT%H%M%SZ")


def _scope(region: str, service: str, now: datetime) -> str:
    return f"{_stamp(now)[:8]}/{region}/{service}/aws4_request"


def _sign(
    credentials: AwsCredentials,
    method: str,
    url: str,
    headers: Mapping[str, str],
    payload_hash: str,
    region: str,
    service: str,
    now: datetime,
) -> tuple[str, str]:
    """(signed header names, signature)."""
    parts = urlsplit(url)
    canonical = {k.lower(): " ".join(v.split()) for k, v in headers.items()}
    canonical["host"] = parts.netloc
    names = ";".join(sorted(canonical))
    request = "\n".join(
        [
            method,
            quote(parts.path or "/", safe="/-_.~"),
            parts.query,
            *(f"{name}:{canonical[name]}" for name in sorted(canonical)),
            "",
            names,
            payload_hash,
        ]
    )
    to_sign = "\n".join(
        [
            ALGORITHM,
            _stamp(now),
            _scope(region, service, now),
            hashlib.sha256(request.encode()).hexdigest(),
        ]
    )
    key = f"AWS4{credentials.secret_key}".encode()
    for part in (_stamp(now)[:8], region, service, "aws4_request"):
        key = hmac.new(key, part.encode(), hashlib.sha256).digest()
    return names, hmac.new(key, to_sign.encode(), hashlib.sha256).hexdigest()
