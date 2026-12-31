"""Make the signing key pair and sign license keys. For the KubeiQ vendor, run offline.

Run it from the backend folder, which has the packages it needs (or use ``issue-license.sh``
beside this file, which does that for you):

    uv run python ../ee/tools/license_tool.py keygen --key-id 2027-a --out ~/kubeiq-license-2027-a.pem
    uv run python ../ee/tools/license_tool.py sign --private-key ~/kubeiq-license-2027-a.pem \\
        --customer "Acme GmbH" --plan pro
    uv run python ../ee/tools/license_tool.py show <license key>

``sign`` needs only the customer and the plan: the limits and features come from the plan
(``kubeiq/auth/plans.py``), the license runs for 12 months, and the key id is found from the key
file. ``KUBEIQ_LICENSE_PRIVATE_KEY`` can hold the path of the key file and ``KUBEIQ_LICENSE_LEDGER``
the path of a list of what was issued. Every one of these can be given on the command line instead.

The private key never goes into a repository, an image, CI or a chat. Whoever has it can sign
licenses that every KubeiQ install accepts.
"""  # noqa: E501 - commands on one line

import argparse
import base64
import calendar
import getpass
import json
import os
import secrets
import sys
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from pydantic import ValidationError

from kubeiq.auth import plans
from kubeiq.auth.plan import Limits
from kubeiq_ee.licensing.keys import TRUSTED_KEYS
from kubeiq_ee.licensing.token import KEY_ID, License, LicenseError, decode, encode

PLANS = ("pro", "enterprise")  # what each includes is in kubeiq/auth/plans.py
_USUAL: Any = object()  # a limit that was not given: the plan's own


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


def _key_id_text(text: str) -> str:
    if not KEY_ID.fullmatch(text):
        raise argparse.ArgumentTypeError("up to 32 lowercase letters, digits and dashes")
    return text


def _count(text: str) -> int:
    if not text.isdecimal() or int(text) < 1:
        raise argparse.ArgumentTypeError("a number from 1")
    return int(text)


def _env_path(name: str) -> Path | None:
    value = os.environ.get(name, "").strip()
    return Path(value) if value else None


def _passphrase(prompt: str) -> str:
    return getpass.getpass(prompt)


def _outside_repositories(path: Path, what: str) -> Path:
    """Where secrets and customer names are kept is never inside a repository."""
    path = path.expanduser().resolve()
    for folder in path.parents:
        if (folder / ".git").exists():
            raise ToolError(f"{path} is inside the repository {folder}. Keep {what} outside it")
    return path


def keygen(args: argparse.Namespace) -> None:
    out = _outside_repositories(args.out, "the key")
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


def _later(start: date, months: int) -> date:
    """The same day ``months`` later, or the last day of that month."""
    year, month = divmod(start.month - 1 + months, 12)
    year, month = start.year + year, month + 1
    return date(year, month, min(start.day, calendar.monthrange(year, month)[1]))


def _key_id(private: Ed25519PrivateKey, given: str | None, path: Path) -> str:
    """The id KubeiQ knows this key by. Refuses a key that would sign licenses nobody accepts."""
    public = public_text(private)
    ids = [key_id for key_id, known in TRUSTED_KEYS.items() if known == public]
    if given is None:
        if not ids:
            raise ToolError(
                f"{path} is not one of the keys in TRUSTED_KEYS. Give --key-id to sign anyway, "
                "for a key that is not released yet"
            )
        return ids[0]
    known = TRUSTED_KEYS.get(given)
    if known and known != public:
        raise ToolError(
            f"{path} is not the key {given} that KubeiQ trusts. Customers could not use this "
            "license"
        )
    if not known:
        print(
            f"Warning: {given} is not in TRUSTED_KEYS yet, so no released KubeiQ accepts "
            "this license",
            file=sys.stderr,
        )
    return given


def _limits(args: argparse.Namespace) -> Limits:
    """The plan's limits (kubeiq/auth/plans.py), unless this deal says otherwise."""
    usual = plans.get(args.plan).limits.model_dump()
    asked = {what: getattr(args, what) for what in usual if getattr(args, what) is not _USUAL}
    return Limits(**(usual | asked))


def _record(ledger: Path, license_: License, key_id: str) -> None:
    """One line per license issued: what was sold, never the key. For renewals and questions."""
    ledger = _outside_repositories(ledger, "the list of customers")
    line = json.loads(license_.model_dump_json()) | {"key_id": key_id}
    handle = os.open(ledger, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    with os.fdopen(handle, "a") as file:
        file.write(json.dumps(line) + "\n")


def sign(args: argparse.Namespace) -> None:
    issued = datetime.now(UTC).date()
    if args.expires:
        expires = args.expires
    elif args.days is not None:
        expires = issued + timedelta(days=args.days)
    else:
        expires = _later(issued, args.months if args.months is not None else 12)
    if expires <= issued:
        raise ToolError(f"The end date {expires} is not after today ({issued})")
    if args.private_key is None:
        raise ToolError("Give --private-key, or set KUBEIQ_LICENSE_PRIVATE_KEY to its path")
    private = _load_private(args.private_key)
    key_id = _key_id(private, args.key_id, args.private_key)
    try:
        license_ = License(
            id=f"lic_{secrets.token_hex(6)}",
            customer=args.customer.strip(),
            plan=args.plan,
            limits=_limits(args),
            # What the plan includes is decided by KubeiQ when it reads the license, so a
            # feature that joins the plan later reaches this customer too. Listed here as well,
            # for the record, with what this deal adds.
            features=sorted(plans.flags(args.plan) | set(args.feature)),
            issued=issued,
            expires=expires,
        )
    except ValidationError as exc:
        raise ToolError(str(exc)) from exc
    token = encode(license_, key_id, private.sign)
    decode(token, {key_id: public_text(private)})  # never hand out a key that does not verify
    if args.ledger is not None:
        _record(args.ledger, license_, key_id)
    print(license_.model_dump_json(indent=2), file=sys.stderr)
    print(
        f"{license_.plan.capitalize()} for {license_.customer}, valid until {expires} "
        f"(then 14 days of grace)",
        file=sys.stderr,
    )
    print(token)


def show(args: argparse.Namespace) -> None:
    print(decode(args.token, TRUSTED_KEYS).model_dump_json(indent=2))


def parser() -> argparse.ArgumentParser:
    root = argparse.ArgumentParser(description="KubeiQ license keys (vendor only, run offline)")
    commands = root.add_subparsers(required=True, metavar="command")

    make = commands.add_parser("keygen", help="make a signing key pair")
    make.add_argument("--key-id", type=_key_id_text, required=True, help="for example 2027-a")
    make.add_argument("--out", type=Path, required=True, help="private key file to create")
    make.add_argument("--no-passphrase", action="store_true", help="save it unencrypted")
    make.set_defaults(run=keygen)

    write = commands.add_parser("sign", help="sign a license key; prints it on stdout")
    write.add_argument("--customer", required=True)
    write.add_argument("--plan", choices=PLANS, required=True)
    write.add_argument(
        "--private-key",
        type=Path,
        default=_env_path("KUBEIQ_LICENSE_PRIVATE_KEY"),
        help="the key file; default: the path in KUBEIQ_LICENSE_PRIVATE_KEY",
    )
    write.add_argument("--key-id", type=_key_id_text, help="default: found from the key file")
    for what in ("users", "projects", "clusters"):
        write.add_argument(
            f"--{what}",
            type=_limit,
            default=_USUAL,
            help="a number or unlimited; default: the plan's",
        )
    write.add_argument(
        "--feature", action="append", default=[], help="a feature beyond the plan; repeatable"
    )
    end = write.add_mutually_exclusive_group()
    end.add_argument("--months", type=_count, help="valid this many months (default 12)")
    end.add_argument("--days", type=_count, help="valid for this many days from today")
    end.add_argument("--expires", type=date.fromisoformat, help="last valid day, YYYY-MM-DD")
    write.add_argument(
        "--ledger",
        type=Path,
        default=_env_path("KUBEIQ_LICENSE_LEDGER"),
        help="add a line about this license (not the key) to this file, outside any repository",
    )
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
