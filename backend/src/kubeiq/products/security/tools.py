"""The programs Cluster Security runs (ADR 0016, 0072): pinned versions, checked installs.

KubeiQ downloads each one once into ``<data_dir>/scanners`` the first time it is needed, checks
the download against the SHA-256 pinned here and keeps only the binary, which is held to a
SHA-256 pinned here too, before every use. An admin can point at
preinstalled binaries instead (``KUBEIQ_TRIVY_PATH``, ``KUBEIQ_KUBESCAPE_PATH``,
``KUBEIQ_COSIGN_PATH``), for air-gapped installs. A program on PATH is never used: its version
and output format are unknown.

A pin is changed in this file only, together with ``released`` and ``pinned``, after
``python -m kubeiq.products.security.pins`` verified the publisher's signature on every download
(ADR 0072). The digest here is what every install is held to afterwards.
"""

import asyncio
import hashlib
import io
import os
import platform
import sys
import tarfile
import time
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Literal
from urllib.parse import urljoin

import httpx

from kubeiq.core import public_https
from kubeiq.core.config import get_settings

ToolName = Literal["trivy", "kubescape", "cosign"]
# What a scan runs. Cosign is installed when signatures are first verified, not for a scan.
TOOLS: tuple[ToolName, ...] = ("trivy", "kubescape")
GITHUB_ACTIONS = "https://token.actions.githubusercontent.com"


@dataclass(frozen=True)
class Asset:
    url: str
    sha256: str  # of the download
    # Of the program inside, when the download is an archive: what the installed file is held to
    # before every use. Written by hand from ``pins.py``, which prints it after it verified the
    # download's signature.
    binary_sha256: str | None = None


@dataclass(frozen=True)
class Signed:
    """How the publisher signs a release (Sigstore, keyless), for ``pins.py``.

    ``identity`` is a pattern for the signer in the certificate: the publisher's own release
    workflow at this version's tag, or its release account. A signature by anyone else fails."""

    identity: str
    issuer: str = GITHUB_ACTIONS
    # Each download has a bundle beside it: its address plus this ending.
    bundle: str | None = None
    # Or one signed list of checksums: its address; ".sig" and ".pem" are beside it.
    checksums: str | None = None


@dataclass(frozen=True)
class Tool:
    name: ToolName
    version: str
    binary: str
    assets: dict[str, Asset]  # "<os>-<arch>" -> archive, or the binary itself (``plain``)
    signed: Signed
    released: date  # by its publisher
    pinned: date  # here: at least MIN_AGE later, so a bad release has time to be found
    plain: bool = False  # the download is the binary, not an archive that holds it


MIN_AGE_DAYS = 14


_TRIVY = "https://github.com/aquasecurity/trivy/releases/download/v0.75.0/trivy_0.75.0_"
_KUBESCAPE = "https://github.com/kubescape/kubescape/releases/download/v4.0.15/kubescape_4.0.15_"
_KUBESCAPE_SUMS = (
    "https://github.com/kubescape/kubescape/releases/download/v4.0.15/checksums.sha256"
)
_COSIGN = "https://github.com/sigstore/cosign/releases/download/v3.1.7/cosign-"

REGISTRY: dict[ToolName, Tool] = {
    "trivy": Tool(
        "trivy",
        "0.75.0",
        "trivy",
        {
            "linux-amd64": Asset(
                _TRIVY + "Linux-64bit.tar.gz",
                "c6e65abddb348e25f10549df887045629cf28cc72453cd1c63acb717316b3f3f",
                "93f9da8e4ba5e0c1c76d8234ed2494cf9afb0a96fd21953e424bb795f3299b8e",
            ),
            "linux-arm64": Asset(
                _TRIVY + "Linux-ARM64.tar.gz",
                "a1ee9f6ffb7d112b64ff726a2a0717c21175c1114361391f4a132956751a13b3",
                "869e310e208f0f2e3e90e4f842cc6adaa2b2c046fecbaade481e6b23fcc8f2a9",
            ),
            "darwin-amd64": Asset(
                _TRIVY + "macOS-64bit.tar.gz",
                "291edaa9778acbe4693d067b5ad60ee11570e5ac68296e85595417528ca641e4",
                "484287e06ab2e4038c42ba396da8637aaaca0967e3e65840563706a0284169b4",
            ),
            "darwin-arm64": Asset(
                _TRIVY + "macOS-ARM64.tar.gz",
                "4a77108cccf8e55c8d6823e1e759939a622277e66cd0daa3c1fc621ed69e4568",
                "32b84c068e11e5381fc85d3fe2e8ac238659ab22524ce1b2b9dfcbd0b1f7331a",
            ),
        },
        Signed(
            r"^https://github\.com/aquasecurity/trivy/\.github/workflows/.+@refs/tags/v0\.75\.0$",
            bundle=".sigstore.json",
        ),
        released=date(2026, 10, 1),
        pinned=date(2026, 11, 1),
    ),
    "kubescape": Tool(
        "kubescape",
        "4.0.15",
        "kubescape",
        {
            "linux-amd64": Asset(
                _KUBESCAPE + "linux_amd64.tar.gz",
                "6c9fd51bcdcd1093d19383ef20e1c58c2bf83c9026073f8dcc786680ed2a0093",
                "011569dbcde85afc96cf63262e4f967166b6680fd70a623e9065334b6767b244",
            ),
            "linux-arm64": Asset(
                _KUBESCAPE + "linux_arm64.tar.gz",
                "416326e66c5d6cd5a542fceb912072e7c5dc2bb313d6c35d5dd13ff8fc26d31d",
                "eb1ab035ead666df9ceb263d2c8fd7ae5302eaa3c9544ec64144c36c91e3d455",
            ),
            "darwin-amd64": Asset(
                _KUBESCAPE + "darwin_amd64.tar.gz",
                "b1156cf76b6f8ab42558dbcf01d79a928991b47dae9aae4077610ad6ff54e961",
                "8675e08968f55c1acb11a3ce16ef43f277fdfca491fc9ec7173c173d2a59f9d5",
            ),
            "darwin-arm64": Asset(
                _KUBESCAPE + "darwin_arm64.tar.gz",
                "73d7fa93c3071b7cb137e4e56f1be56290d1d83dc3fcb191214d670515aea499",
                "53d0204518d34b30ef47d29a06f37630e67b06543722978cadcc17fb759211e8",
            ),
        },
        Signed(
            r"^https://github\.com/kubescape/kubescape/\.github/workflows/.+@refs/tags/v4\.0\.15$",
            checksums=_KUBESCAPE_SUMS,
        ),
        released=date(2026, 9, 29),
        pinned=date(2026, 11, 1),
    ),
    "cosign": Tool(
        "cosign",
        "3.1.7",
        "cosign",
        {
            "linux-amd64": Asset(
                _COSIGN + "linux-amd64",
                "51c91de4d1a42872db0067b48518175e8cb08f6c1d53c21bdc8cb1c552f53afe",
            ),
            "linux-arm64": Asset(
                _COSIGN + "linux-arm64",
                "c84ae4e7cf6e53144927a255cc74f160d737d916332d2e78eec681ec33b90977",
            ),
            "darwin-amd64": Asset(
                _COSIGN + "darwin-amd64",
                "95e7b4de8ede9874d7e3550e80ba792341490fa6ad33b8dd704dec9fa86943b6",
            ),
            "darwin-arm64": Asset(
                _COSIGN + "darwin-arm64",
                "b631fe3891235e5359c0564b789b958862b36cb16ef476954caac7e57c150522",
            ),
        },
        Signed(
            r"^keyless@projectsigstore\.iam\.gserviceaccount\.com$",
            issuer="https://accounts.google.com",
            bundle=".sigstore.json",
        ),
        released=date(2026, 12, 17),
        pinned=date(2026, 12, 31),
        plain=True,
    ),
}


class ToolError(RuntimeError):
    pass


def platform_key() -> str:
    machine = platform.machine().lower()
    arch = {"x86_64": "amd64", "amd64": "amd64", "aarch64": "arm64", "arm64": "arm64"}.get(
        machine, machine
    )
    return f"{'darwin' if sys.platform == 'darwin' else 'linux'}-{arch}"


def home() -> Path:
    return Path(get_settings().data_dir) / "scanners"


def override(name: ToolName) -> str | None:
    settings = get_settings()
    paths: dict[ToolName, str | None] = {
        "trivy": settings.trivy_path,
        "kubescape": settings.kubescape_path,
        "cosign": settings.cosign_path,
    }
    return paths[name]


def pinned(name: ToolName) -> str | None:
    """The start of the checksum this platform's download must have. None for a scanner an admin
    provides, which KubeiQ runs as it is, and where there is no build."""
    if override(name):
        return None
    asset = REGISTRY[name].assets.get(platform_key())
    return asset.sha256[:12] if asset else None


def kube_linter() -> Path | None:
    """KubeLinter runs only when an admin provides it (ADR 0032): KubeiQ installs nothing it has
    no pinned checksum for."""
    custom = get_settings().kube_linter_path
    if not custom:
        return None
    path = Path(custom)
    if not path.is_file():
        raise ToolError(f"KubeLinter is set to {custom}, which does not exist")
    return path


def installed_path(name: ToolName) -> Path:
    tool = REGISTRY[name]
    return home() / f"{name}-{tool.version}" / tool.binary


def resolve(name: ToolName) -> Path | None:
    """The binary to run, or None when it still has to be installed."""
    if custom := override(name):
        path = Path(custom)
        if not path.is_file():
            raise ToolError(f"{name} is set to {custom}, which does not exist")
        return path
    path = installed_path(name)
    return path if path.is_file() and intact(name, path) else None


_checked: dict[str, tuple[int, int]] = {}  # binary -> the size and time it was last hashed at


def expected_digest(name: ToolName) -> str | None:
    """What the installed binary must hash to: pinned in this file, for a program that is its own
    download (Cosign) and for one that came out of an archive alike. Nothing on disk is trusted
    to say what the binary should be."""
    tool = REGISTRY[name]
    asset = tool.assets.get(platform_key())
    if asset is None:
        return None
    return asset.sha256 if tool.plain else asset.binary_sha256


def intact(name: ToolName, path: Path) -> bool:
    """Whether the installed binary is still the one that was verified, checked before every use.
    Hashed again only when the file's size or time changed. A binary that fails is installed
    again from the pinned download, never run."""
    try:
        stat = path.stat()
    except OSError:
        return False
    seen = (stat.st_size, stat.st_mtime_ns)
    if _checked.get(str(path)) == seen:
        return True
    expected = expected_digest(name)
    digest = hashlib.sha256()
    try:
        with path.open("rb") as file:
            while chunk := file.read(1024 * 1024):
                digest.update(chunk)
    except OSError:
        return False
    if expected is None or digest.hexdigest() != expected:
        _checked.pop(str(path), None)
        return False
    _checked[str(path)] = seen
    return True


def extract(name: ToolName, archive: bytes, sha256: str) -> bytes:
    """The program's binary from a download, after checking the download's digest."""
    digest = hashlib.sha256(archive).hexdigest()
    if digest != sha256:
        raise ToolError(f"The {name} download does not match its pinned checksum")
    if REGISTRY[name].plain:
        return archive
    binary = REGISTRY[name].binary
    with tarfile.open(fileobj=io.BytesIO(archive), mode="r:gz") as tar:
        for member in tar.getmembers():
            if member.isfile() and member.name.rsplit("/", 1)[-1] == binary:
                data = tar.extractfile(member)
                if data is not None:
                    return data.read()
    raise ToolError(f"The {name} download has no {binary} binary")


MAX_ARCHIVE = 400 * 1024 * 1024
MAX_HOPS = 5


def _download_public(name: str, url: str) -> bytes:
    """On KubeiQ Cloud: every hop of the download is HTTPS to a public address, and the
    connection goes to the address that was checked (ADR 0085). Blocks."""
    deadline = time.monotonic() + 600
    try:
        for _ in range(MAX_HOPS):
            answer = public_https.get(url, {}, deadline=deadline, max_bytes=MAX_ARCHIVE)
            if answer.status == 200:
                return answer.body
            where = answer.headers.get("Location")
            if answer.status not in (301, 302, 303, 307, 308) or not where:
                raise ToolError(f"Could not download {name}: the server answered {answer.status}")
            url = urljoin(url, where)
    except public_https.FetchError as exc:
        raise ToolError(f"Could not download {name}: {exc}") from exc
    raise ToolError(f"Could not download {name}: too many redirects")


async def install(name: ToolName, client: httpx.AsyncClient | None = None) -> Path:
    """Download, verify and install one scanner. Safe to call when it is already there."""
    if (path := resolve(name)) is not None:
        return path
    tool = REGISTRY[name]
    asset = tool.assets.get(platform_key())
    if asset is None:
        raise ToolError(f"{name} has no build for {platform_key()}")
    if client is None and get_settings().hosted:
        archive = await asyncio.to_thread(_download_public, name, asset.url)
    else:
        own = client is None
        http = client or httpx.AsyncClient(follow_redirects=True, timeout=600)
        try:
            response = await http.get(asset.url)
            response.raise_for_status()
            archive = response.content
        except httpx.HTTPError as exc:
            raise ToolError(f"Could not download {name}: {exc}") from exc
        finally:
            if own:
                await http.aclose()
    binary = extract(name, archive, asset.sha256)
    if hashlib.sha256(binary).hexdigest() != expected_digest(name):
        raise ToolError(f"The {name} program in the download does not match its pinned checksum")
    target = installed_path(name)
    target.parent.mkdir(parents=True, exist_ok=True)
    partial = target.with_suffix(".partial")
    partial.write_bytes(binary)
    os.chmod(partial, 0o700)  # only KubeiQ's own user runs it
    partial.replace(target)
    _checked.pop(str(target), None)
    return target
