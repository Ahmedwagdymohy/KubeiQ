"""Encryption at rest for secrets saved in Settings (Fernet: AES-128-CBC + HMAC-SHA256)."""

import base64
import hashlib
import hmac
import os
from functools import lru_cache
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken
from loguru import logger

from kubeiq.core.config import get_settings

KEY_FILE = ".kubeiq-secret.key"
# KUBEIQ_SECRET_KEY=fernet:<contents of the key file> keeps using a generated key, so an install can
# move its key into a Kubernetes Secret or an env file without losing what it has encrypted.
RAW_PREFIX = "fernet:"


class SecretError(RuntimeError):
    pass


def _key_from_passphrase(passphrase: str) -> bytes:
    if passphrase.startswith(RAW_PREFIX):
        return passphrase.removeprefix(RAW_PREFIX).strip().encode()
    # Any KUBEIQ_SECRET_KEY string works; derive a proper 32-byte Fernet key from it.
    return base64.urlsafe_b64encode(hashlib.sha256(passphrase.encode()).digest())


def _load_or_create_key(data_dir: Path) -> bytes:
    path = data_dir / KEY_FILE
    if path.exists():
        return path.read_bytes().strip()
    data_dir.mkdir(parents=True, exist_ok=True)
    key = Fernet.generate_key()
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as handle:
        handle.write(key)
    logger.info("Generated a new settings encryption key at {}", path)
    return key


def _key() -> bytes:
    settings = get_settings()
    if settings.secret_key:
        return _key_from_passphrase(settings.secret_key.get_secret_value())
    return _load_or_create_key(Path(settings.data_dir))


@lru_cache
def _fernet() -> Fernet:
    return Fernet(_key())


def prepare() -> None:
    """Create or check the key at startup: a first backup then holds it, and a malformed one stops
    the start instead of the first saved secret."""
    _fernet()


@lru_cache
def _fingerprint_key() -> bytes:
    return hashlib.sha256(b"kubeiq-fingerprint:" + _key()).digest()


def fingerprint(value: str) -> str:
    """Tells whether a value changed without keeping it. Keyed, so a short or common value
    cannot be found by hashing guesses."""
    return hmac.new(_fingerprint_key(), value.encode(), hashlib.sha256).hexdigest()[:20]


def encrypt(value: str) -> str:
    return _fernet().encrypt(value.encode()).decode()


def decrypt(token: str) -> str:
    try:
        return _fernet().decrypt(token.encode()).decode()
    except InvalidToken as exc:
        raise SecretError(
            "A saved secret cannot be decrypted. The encryption key changed; "
            "set KUBEIQ_SECRET_KEY back or save the setting again"
        ) from exc
