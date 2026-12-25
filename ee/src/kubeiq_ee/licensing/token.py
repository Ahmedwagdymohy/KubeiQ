"""The license key format: ``kql1.<key id>.<license>.<signature>``.

``<license>`` is the JSON of ``License`` and ``<signature>`` an Ed25519 signature over everything
before it, both base64url without padding. The signature is checked before the JSON is read.
"""

import base64
import binascii
import re
from collections.abc import Callable, Mapping
from datetime import date
from typing import Annotated, Literal, Self

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from kubeiq.auth.plan import Limits

PREFIX = "kql1"
KEY_ID = re.compile(r"[a-z0-9][a-z0-9-]{0,31}")
MAX_LENGTH = 8192  # a real key is a few hundred characters

Feature = Annotated[str, Field(pattern=r"^[a-z0-9][a-z0-9-]*$", max_length=64)]


class LicenseError(Exception):
    """A key that cannot be used. The message is for the admin who pasted it."""


class License(BaseModel):
    """What was sold. Unknown fields are ignored, so an older KubeiQ can read a newer license."""

    model_config = ConfigDict(frozen=True)

    id: str = Field(min_length=1, max_length=64)
    customer: str = Field(min_length=1, max_length=200)
    plan: Literal["pro", "enterprise"]
    limits: Limits
    features: list[Feature] = Field(max_length=100)
    issued: date
    expires: date  # the last day it is valid (UTC)

    @model_validator(mode="after")
    def _ends_after_it_starts(self) -> Self:
        if self.expires < self.issued:
            raise ValueError("a license cannot end before it was issued")
        return self


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _unb64(text: str) -> bytes:
    data = base64.b64decode(text + "=" * (-len(text) % 4), altchars=b"-_", validate=True)
    if _b64(data) != text:  # one spelling per key, so a changed character never goes unnoticed
        raise binascii.Error("not canonical")
    return data


def encode(license_: License, key_id: str, sign: Callable[[bytes], bytes]) -> str:
    if not KEY_ID.fullmatch(key_id):
        raise ValueError("A key id is up to 32 lowercase letters, digits and dashes")
    signed = f"{PREFIX}.{key_id}.{_b64(license_.model_dump_json().encode())}"
    return f"{signed}.{_b64(sign(signed.encode()))}"


def clean(token: str) -> str:
    """Email clients wrap long lines: spaces and line breaks are never part of a key."""
    return "".join(token.split())


def decode(token: str, trusted: Mapping[str, str]) -> License:
    """The license in ``token``, or LicenseError. Says nothing about whether it has ended."""
    token = clean(token)
    parts = token.split(".")
    if len(token) > MAX_LENGTH or len(parts) != 4 or parts[0] != PREFIX:
        raise LicenseError(
            f"This is not a KubeiQ license key. Paste the whole key; it starts with {PREFIX}"
        )
    _, key_id, payload, signature = parts
    if not KEY_ID.fullmatch(key_id) or key_id not in trusted:
        # The id is only repeated back when it looks like one: it is still unchecked input.
        named = f" ({key_id})" if KEY_ID.fullmatch(key_id) else ""
        raise LicenseError(
            f"This license key was signed with a key this version of KubeiQ does not know{named}. "
            "Update KubeiQ and try again, or ask for a new license key"
        )
    public = Ed25519PublicKey.from_public_bytes(base64.b64decode(trusted[key_id], validate=True))
    try:
        public.verify(_unb64(signature), f"{PREFIX}.{key_id}.{payload}".encode())
    except (InvalidSignature, ValueError) as exc:  # binascii.Error is a ValueError
        raise LicenseError(
            "This license key was changed or is incomplete: its signature does not match. "
            "Copy it again from the original message"
        ) from exc
    try:
        return License.model_validate_json(_unb64(payload))
    except (ValidationError, ValueError) as exc:
        raise LicenseError(
            "This license key is genuine but this version of KubeiQ cannot read it. Update KubeiQ"
        ) from exc
