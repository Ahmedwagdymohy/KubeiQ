"""The key format and its checks."""

import base64
import json

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from pydantic import ValidationError

from conftest import Vendor
from kubeiq_ee.licensing.keys import TRUSTED_KEYS
from kubeiq_ee.licensing.token import KEY_ID, LicenseError, decode


def test_a_signed_license_reads_back(vendor: Vendor) -> None:
    found = decode(vendor.license(), vendor.trusted)
    assert (found.customer, found.plan) == ("Acme GmbH", "pro")
    assert (found.limits.users, found.limits.clusters) == (5, None)


def test_line_breaks_from_an_email_do_not_matter(vendor: Vendor) -> None:
    token = vendor.license()
    wrapped = "  " + "\r\n ".join(token[i : i + 40] for i in range(0, len(token), 40)) + "\n"
    assert decode(wrapped, vendor.trusted).id == "lic_1"


def test_changing_any_character_is_refused(vendor: Vendor) -> None:
    token = vendor.license()
    for at, old in enumerate(token):
        for new in ("A", "B", "+", "é"):
            if new != old:
                with pytest.raises(LicenseError):
                    decode(token[:at] + new + token[at + 1 :], vendor.trusted)
    for cut in range(len(token)):
        with pytest.raises(LicenseError):
            decode(token[:cut], vendor.trusted)


def test_raised_limits_with_the_old_signature_are_refused(vendor: Vendor) -> None:
    prefix, key_id, payload, signature = vendor.license().split(".")
    data = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    data["limits"]["users"] = None
    forged = base64.urlsafe_b64encode(json.dumps(data).encode()).rstrip(b"=").decode()
    with pytest.raises(LicenseError, match="changed or is incomplete"):
        decode(f"{prefix}.{key_id}.{forged}.{signature}", vendor.trusted)


def test_another_signer_is_refused(vendor: Vendor) -> None:
    same_id = Vendor()
    with pytest.raises(LicenseError, match="signature does not match"):
        decode(same_id.license(), vendor.trusted)
    other_id = Vendor("other-1")
    with pytest.raises(LicenseError, match=r"does not know \(other-1\)"):
        decode(other_id.license(), vendor.trusted)


@pytest.mark.parametrize(
    "text", ["", "hello", "kql1.a.b", "kql2.a.b.c", "kql1.a.b.c.d", "k" * 9000]
)
def test_other_text_is_not_a_license_key(vendor: Vendor, text: str) -> None:
    with pytest.raises(LicenseError, match="not a KubeiQ license key"):
        decode(text, vendor.trusted)


def test_a_signed_license_from_a_newer_version(vendor: Vendor) -> None:
    def signed(payload: dict[str, object]) -> str:
        body = base64.urlsafe_b64encode(json.dumps(payload).encode()).rstrip(b"=").decode()
        text = f"kql1.{vendor.key_id}.{body}"
        signature = base64.urlsafe_b64encode(vendor.private.sign(text.encode()))
        return f"{text}.{signature.rstrip(b'=').decode()}"

    base = decode(vendor.license(), vendor.trusted).model_dump(mode="json")
    assert decode(signed(base | {"new_field": 1}), vendor.trusted).id == "lic_1"
    with pytest.raises(LicenseError, match="Update KubeiQ"):
        decode(signed(base | {"plan": "ultimate"}), vendor.trusted)
    del base["limits"]["users"]  # a missing limit is an error, never "unlimited"
    with pytest.raises(LicenseError, match="Update KubeiQ"):
        decode(signed(base), vendor.trusted)


def test_a_license_cannot_end_before_it_starts(vendor: Vendor) -> None:
    with pytest.raises(ValidationError):
        vendor.license(expires="2026-01-01")


def test_the_shipped_keys_are_real_public_keys() -> None:
    for key_id, public in TRUSTED_KEYS.items():
        assert KEY_ID.fullmatch(key_id)
        Ed25519PublicKey.from_public_bytes(base64.b64decode(public, validate=True))
