"""Credentials for private image registries (ADR 0032): an admin saves them, encrypted, and only
an image scan uses them, only for the registry they were saved for.

The password is write-only: no answer, log line or audit record holds it.
"""

import ipaddress
import re
from datetime import datetime

from pydantic import BaseModel, Field, SecretStr
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from kubeiq.db.models import DEFAULT_ORG, RegistryCredential
from kubeiq.investigations.models import UtcDatetime
from kubeiq.settings.crypto import SecretError, decrypt, encrypt

MAX_REGISTRIES = 50
DOCKER_HUB = "docker.io"
_HUB_NAMES = {"docker.io", "index.docker.io", "registry-1.docker.io", "hub.docker.com"}
_LABEL = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
# One word alone would be a folder of Docker Hub in an image name; with a port it is a host.
_HOST = re.compile(rf"^(?:{_LABEL}(?:\.{_LABEL})+|{_LABEL}(?=:))(?::([1-9][0-9]{{0,4}}))?$")


class RegistryError(ValueError):
    """What was entered cannot be saved; the message is for the admin."""


def clean_host(raw: str) -> str:
    """The registry's host as image names spell it, with a port when it has one. Refuses anything
    else, and hosts a scanner would talk to without encryption."""
    host = raw.strip().lower().removeprefix("https://").rstrip("/")
    found = _HOST.match(host)
    if not found or len(host) > 253:
        raise RegistryError(
            "Enter only the registry's host, such as ghcr.io or registry.example.com"
        )
    if found.group(1) and int(found.group(1)) > 65535:
        raise RegistryError("The port must be at most 65535")
    name = host.partition(":")[0]
    if name in _HUB_NAMES:
        return DOCKER_HUB
    if name == "localhost" or name.endswith((".local", ".localhost")) or _is_private(name):
        # Image tools use plain HTTP for these, which would show the password on the network.
        raise RegistryError(
            "Image tools reach this kind of address without encryption. "
            "Use the registry's own domain name with HTTPS"
        )
    return host


def _is_private(name: str) -> bool:
    try:
        return not ipaddress.ip_address(name).is_global
    except ValueError:
        # "127.1" and the like are read as addresses by some tools.
        return bool(re.fullmatch(r"[0-9.]+", name))


class RegistryIn(BaseModel):
    host: str = Field(max_length=300)
    username: str = Field(min_length=1, max_length=255)
    # None keeps the saved one, when the registry is already there.
    password: SecretStr | None = Field(default=None, min_length=1, max_length=16_384)


class RegistryOut(BaseModel):
    host: str
    username: str
    password_set: bool = True
    created_by: str
    updated_at: UtcDatetime


class Credential(BaseModel):
    """What one scan gets, in memory only."""

    host: str
    username: str
    password: SecretStr


async def rows(session: AsyncSession) -> list[RegistryCredential]:
    query = select(RegistryCredential).where(RegistryCredential.org_id == DEFAULT_ORG)
    return list((await session.execute(query.order_by(RegistryCredential.host))).scalars())


def view(row: RegistryCredential) -> RegistryOut:
    return RegistryOut(
        host=row.host,
        username=row.username,
        created_by=row.created_by,
        updated_at=row.updated_at,
    )


async def find(session: AsyncSession, host: str) -> RegistryCredential | None:
    query = select(RegistryCredential).where(
        RegistryCredential.org_id == DEFAULT_ORG, RegistryCredential.host == host
    )
    return (await session.execute(query)).scalar_one_or_none()


async def save(
    session: AsyncSession, body: RegistryIn, by: str, now: datetime
) -> tuple[RegistryCredential, bool]:
    """Add a registry, or replace what is saved for its host. True when it is new."""
    host = clean_host(body.host)
    if not body.username.isprintable() or body.username != body.username.strip():
        raise RegistryError("The username holds characters that are not allowed")
    row = await find(session, host)
    created = row is None
    if row is None:
        if body.password is None:
            raise RegistryError("Enter the password or token")
        count = select(func.count()).select_from(RegistryCredential)
        if ((await session.execute(count)).scalar() or 0) >= MAX_REGISTRIES:
            raise RegistryError(f"There are {MAX_REGISTRIES} registries, the most allowed")
        row = RegistryCredential(host=host, username="", password="", created_by=by)
        session.add(row)
    elif body.password is None and body.username != row.username:
        # A saved password is never paired with another name than the one it was entered with.
        raise RegistryError("Enter the password or token for the new username")
    row.username = body.username
    if body.password is not None:
        row.password = encrypt(body.password.get_secret_value())
    row.updated_at = now
    await session.commit()
    return row, created


async def remove(session: AsyncSession, host: str) -> bool:
    row = await find(session, host)
    if row is None:
        return False
    await session.delete(row)
    await session.commit()
    return True


async def credentials(session: AsyncSession) -> tuple[list[Credential], list[str]]:
    """Everything saved, for a scan, and the hosts whose password can no longer be read (the
    encryption key changed)."""
    found, broken = [], []
    for row in await rows(session):
        try:
            password = SecretStr(decrypt(row.password))
        except SecretError:
            broken.append(row.host)
            continue
        found.append(Credential(host=row.host, username=row.username, password=password))
    return found, broken
