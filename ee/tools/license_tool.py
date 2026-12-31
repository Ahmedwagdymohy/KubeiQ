"""Make the signing key pair and sign license keys. For the KubeiQ vendor, run offline.

Run it from the backend folder, which has the packages it needs:

    uv run python ../ee/tools/license_tool.py keygen --key-id 2027-a --out ~/kubeiq-license-2027-a.pem
    uv run python ../ee/tools/license_tool.py sign --key-id 2027-a \\
        --private-key ~/kubeiq-license-2027-a.pem --customer "Acme GmbH" --plan pro \\
        --users 25 --projects 10 --clusters unlimited --days 365
    uv run python ../ee/tools/license_tool.py show <license key>

The private key never goes into a repository, an image, CI or a chat. Whoever has it can sign
licenses that every KubeiQ install accepts.
"""  # noqa: E501 - commands on one line

import argparse
import base64
import getpass
import os
import secrets
import sys
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from pydantic import ValidationError

from kubeiq.auth.plan import Limits
from kubeiq_ee.licensing.keys import TRUSTED_KEYS
from kubeiq_ee.licensing.token import KEY_ID, License, LicenseError, decode, encode

# What each plan includes. Names are checked in code with ``plan.has_feature(name)``.
PLAN_FEATURES = {
    "pro": ["custom-roles"],
    "enterprise": [
        "custom-roles",
        "sso",
        "audit-export",
        "audit-retention",
        "audit-stream",
        "team-ai-keys",
        "managed-hosting",
        "evidence-packs",
        "agent-audit",
    ],
}


class ToolError(Exception):
    pass


def public_text(private: Ed25519PrivateKey) -> str:
    """The public key as ``licensing/keys.py`` holds it."""
    return base64.b64encode(private.public_key().public_bytes_raw()).decode()


def _limit(text: str) -> int | None:
    if text == "unlimited":
        return None
    if not text.isdecimal() or int(text) < 1:
        raise argparse.ArgumentTypeError('a number from 1, or "unlimited"')
    return int(text)


def _key_id(text: str) -> str:
    if not KEY_ID.fullmatch(text):
        raise argparse.ArgumentTypeError("up to 32 lowercase letters, digits and dashes")
    return text


def _passphrase(prompt: str) -> str:
    return getpass.getpass(prompt)


def keygen(args: argparse.Namespace) -> None:
    out: Path = args.out.expanduser().resolve()
    for folder in out.parents:
        if (folder / ".git").exists():
            raise ToolError(f"{out} is inside the repository {folder}. Save the key outside it")
    encryption: serialization.KeySerializationEncryption = serialization.NoEncryption()
    if not args.no_passphrase:
        passphrase = _passphrase("Passphrase for the private key: ")
        if len(passphrase) < 12:
            raise ToolError("Use a passphrase of at least 12 characters")
        if passphrase != _passphrase("Again: "):
            raise ToolError("The passphrases do not match")
        encryption = serialization.BestAvailableEncryption(passphrase.encode())
    private = Ed25519PrivateKey.generate()
    pem = private.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, encryption
    )
    try:
        handle = os.open(out, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError as exc:
        raise ToolError(f"{out} exists already. A signing key is never overwritten") from exc
    with os.fdopen(handle, "wb") as file:
        file.write(pem)
    print(f"Private key: {out} (keep it offline and backed up)", file=sys.stderr)
    print("Add this line to TRUSTED_KEYS in ee/src/kubeiq_ee/licensing/keys.py:", file=sys.stderr)
    print(f'"{args.key_id}": "{public_text(private)}",')


def _load_private(path: Path) -> Ed25519PrivateKey:
    try:
        pem = path.expanduser().read_bytes()
    except OSError as exc:
        raise ToolError(f"Cannot read {path}: {exc.strerror}") from exc
    try:
        password = None
        if b"ENCRYPTED" in pem:
            password = _passphrase("Passphrase for the private key: ").encode()
        private = serialization.load_pem_private_key(pem, password)
    except ValueError as exc:
        raise ToolError("Wrong passphrase, or this is not a private key file") from exc
    if not isinstance(private, Ed25519PrivateKey):
        raise ToolError("This is not an Ed25519 key. Make one with keygen")
    return private


def sign(args: argparse.Namespace) -> None:
    issued = datetime.now(UTC).date()
    expires = args.expires or issued + timedelta(days=args.days)
    if expires <= issued:
        raise ToolError(f"The end date {expires} is not after today ({issued})")
    private = _load_private(args.private_key)
    public = public_text(private)
    known = TRUSTED_KEYS.get(args.key_id)
    if known and known != public:
        raise ToolError(
            f"{args.private_key} is not the key {args.key_id} that KubeiQ trusts. "
            "Customers could not use this license"
        )
    if not known:
        print(
            f"Warning: {args.key_id} is not in TRUSTED_KEYS yet, so no released KubeiQ accepts "
            "this license",
            file=sys.stderr,
        )
    try:
        license_ = License(
            id=f"lic_{secrets.token_hex(6)}",
            customer=args.customer.strip(),
            plan=args.plan,
            limits=Limits(users=args.users, projects=args.projects, clusters=args.clusters),
            features=PLAN_FEATURES[args.plan],
            issued=issued,
            expires=expires,
        )
    except ValidationError as exc:
        raise ToolError(str(exc)) from exc
    token = encode(license_, args.key_id, private.sign)
    decode(token, {args.key_id: public})  # never hand out a key that does not verify
    print(license_.model_dump_json(indent=2), file=sys.stderr)
    print(token)


def show(args: argparse.Namespace) -> None:
    print(decode(args.token, TRUSTED_KEYS).model_dump_json(indent=2))


def parser() -> argparse.ArgumentParser:
    root = argparse.ArgumentParser(description="KubeiQ license keys (vendor only, run offline)")
    commands = root.add_subparsers(required=True, metavar="command")

    make = commands.add_parser("keygen", help="make a signing key pair")
    make.add_argument("--key-id", type=_key_id, required=True, help="for example 2027-a")
    make.add_argument("--out", type=Path, required=True, help="private key file to create")
    make.add_argument("--no-passphrase", action="store_true", help="save it unencrypted")
    make.set_defaults(run=keygen)

    write = commands.add_parser("sign", help="sign a license key; prints it on stdout")
    write.add_argument("--private-key", type=Path, required=True)
    write.add_argument("--key-id", type=_key_id, required=True)
    write.add_argument("--customer", required=True)
    write.add_argument("--plan", choices=sorted(PLAN_FEATURES), required=True)
    for what in ("users", "projects", "clusters"):
        write.add_argument(f"--{what}", type=_limit, required=True, help="a number or unlimited")
    end = write.add_mutually_exclusive_group(required=True)
    end.add_argument("--days", type=int, help="valid for this many days from today")
    end.add_argument("--expires", type=date.fromisoformat, help="last valid day, YYYY-MM-DD")
    write.set_defaults(run=sign)

    read = commands.add_parser("show", help="check a license key against TRUSTED_KEYS and print it")
    read.add_argument("token")
    read.set_defaults(run=show)
    return root


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    try:
        args.run(args)
    except (ToolError, LicenseError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
