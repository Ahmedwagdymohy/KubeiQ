"""The public keys KubeiQ trusts to sign licenses: key id -> public key (Ed25519, base64).

>>> ADD THE PRODUCTION PUBLIC KEY HERE <<<
Make a key pair on a machine you trust, outside any repository:

    cd backend && uv run python ../ee/tools/license_tool.py keygen \\
        --key-id 2027-a --out ~/kubeiq-license-2027-a.pem

It prints the line to paste below. Only the public key goes here; keep the private key file
offline and backed up. While this is empty no license key is accepted, and Settings, License does
not offer to add one.

To change keys, add a second line and sign new licenses with it. Remove the old line only when
every license signed with it has ended.
"""

from collections.abc import Mapping
from types import MappingProxyType

TRUSTED_KEYS: Mapping[str, str] = MappingProxyType(
    {
        # "2027-a": "<public key printed by keygen>",
    }
)
