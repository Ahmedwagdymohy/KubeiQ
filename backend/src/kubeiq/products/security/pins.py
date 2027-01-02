"""Check the pins in ``tools.py`` against their publishers' signatures (ADR 0072).

    uv run python -m kubeiq.products.security.pins            # every pinned program
    uv run python -m kubeiq.products.security.pins trivy      # one

Run by whoever changes a pin, and by CI when ``tools.py`` or this file changes
(``.github/workflows/pins.yml``). It downloads every pinned file,
compares it with the pinned SHA-256, and has Cosign verify the publisher's Sigstore signature:
the signer must be the publisher's own release workflow for exactly that version. Cosign is the
pinned one, installed and digest-checked like any other; with ``KUBEIQ_COSIGN_PATH`` yours.

KubeiQ itself never calls this at runtime. An install is held to the digest in the code, which no
release, mirror or registry can change afterwards.
"""

import asyncio
import hashlib
import sys
import tempfile
from pathlib import Path

import httpx

from kubeiq.products.security import tools
from kubeiq.products.security.tools import Asset, Tool, ToolError

TIMEOUT = 900


class PinError(RuntimeError):
    pass


def structure(tool: Tool) -> list[str]:
    """What is wrong with a pin before anything is downloaded. Also run as a test."""
    wrong: list[str] = []
    if (tool.pinned - tool.released).days < tools.MIN_AGE_DAYS:
        wrong.append(f"pinned less than {tools.MIN_AGE_DAYS} days after its release")
    if not tool.signed.identity.startswith("^") or not tool.signed.identity.endswith("$"):
        wrong.append("the signer's identity is not a whole-line pattern")
    if bool(tool.signed.bundle) == bool(tool.signed.checksums):
        wrong.append("needs exactly one of a bundle per download or a signed list of checksums")
    for platform, asset in sorted(tool.assets.items()):
        if not asset.url.startswith("https://github.com/") or f"/v{tool.version}/" not in asset.url:
            wrong.append(f"{platform}: not this version's release on github.com")
        if len(asset.sha256) != 64 or set(asset.sha256) - set("0123456789abcdef"):
            wrong.append(f"{platform}: not a SHA-256")
        inside = asset.binary_sha256
        if tool.plain != (inside is None):
            wrong.append(f"{platform}: an archive needs the digest of its program, and only it")
        elif inside and (len(inside) != 64 or set(inside) - set("0123456789abcdef")):
            wrong.append(f"{platform}: the program's digest is not a SHA-256")
    return wrong


def listed(checksums: str, asset: Asset) -> bool:
    """Whether a list of checksums (``<sha256>  <file>``) holds this download with this digest."""
    name = asset.url.rsplit("/", 1)[-1]
    for line in checksums.splitlines():
        parts = line.split()
        if len(parts) == 2 and parts[1].lstrip("*") == name:
            return parts[0].lower() == asset.sha256
    return False


def cosign_arguments(tool: Tool, target: Path, proof: dict[str, Path]) -> list[str]:
    """``cosign verify-blob`` for one file. ``proof``: the bundle, or the signature and
    certificate."""
    signer = [
        "--certificate-identity-regexp",
        tool.signed.identity,
        "--certificate-oidc-issuer",
        tool.signed.issuer,
    ]
    if "bundle" in proof:
        return ["verify-blob", "--bundle", str(proof["bundle"]), *signer, str(target)]
    return [
        "verify-blob",
        "--signature",
        str(proof["sig"]),
        "--certificate",
        str(proof["pem"]),
        *signer,
        str(target),
    ]


async def _fetch(http: httpx.AsyncClient, url: str, to: Path) -> bytes:
    response = await http.get(url)
    response.raise_for_status()
    await asyncio.to_thread(to.write_bytes, response.content)
    return response.content


async def _cosign(binary: Path, arguments: list[str]) -> None:
    process = await asyncio.create_subprocess_exec(
        str(binary),
        *arguments,
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.PIPE,
    )
    _, stderr = await asyncio.wait_for(process.communicate(), TIMEOUT)
    if process.returncode != 0:
        raise PinError(stderr.decode(errors="replace").strip()[-600:] or "cosign refused it")


async def verify(tool: Tool, cosign: Path, http: httpx.AsyncClient, folder: Path) -> list[str]:
    """Download and verify every file of one pin. Returns what was verified, raises on the first
    file that is not what the pin says or is not signed by its publisher."""
    if wrong := structure(tool):
        raise PinError(f"{tool.name}: {'; '.join(wrong)}")
    done: list[str] = []
    sums: Path | None = None
    if tool.signed.checksums:
        sums = folder / f"{tool.name}-checksums"
        await _fetch(http, tool.signed.checksums, sums)
        proof = {"sig": folder / f"{tool.name}.sig", "pem": folder / f"{tool.name}.pem"}
        for ending, to in proof.items():
            await _fetch(http, f"{tool.signed.checksums}.{ending}", to)
        await _cosign(cosign, cosign_arguments(tool, sums, proof))
    for platform, asset in sorted(tool.assets.items()):
        target = folder / f"{tool.name}-{platform}"
        data = await _fetch(http, asset.url, target)
        if hashlib.sha256(data).hexdigest() != asset.sha256:
            raise PinError(f"{tool.name} {platform}: the download is not the pinned file")
        if sums is not None:
            if not listed(sums.read_text(), asset):
                raise PinError(f"{tool.name} {platform}: not in the signed list of checksums")
        else:
            bundle = folder / f"{tool.name}-{platform}.bundle"
            await _fetch(http, f"{asset.url}{tool.signed.bundle}", bundle)
            await _cosign(cosign, cosign_arguments(tool, target, {"bundle": bundle}))
        target.unlink()
        if not tool.plain:
            # The program inside the verified archive: what an install is held to on disk.
            inside = hashlib.sha256(tools.extract(tool.name, data, asset.sha256)).hexdigest()
            if inside != asset.binary_sha256:
                raise PinError(f"{tool.name} {platform}: the program inside hashes to {inside}")
        done.append(f"{tool.name} {tool.version} {platform}")
    return done


async def main(names: list[str]) -> int:
    wanted = [tools.REGISTRY[n] for n in names if n in tools.REGISTRY] or list(
        tools.REGISTRY.values()
    )
    try:
        cosign = await tools.install("cosign")
    except ToolError as exc:
        print(f"Cosign could not be installed: {exc}")
        return 1
    failed = 0
    async with httpx.AsyncClient(follow_redirects=True, timeout=TIMEOUT) as http:
        for tool in wanted:
            with tempfile.TemporaryDirectory(prefix="kubeiq-pins-") as folder:
                try:
                    for line in await verify(tool, cosign, http, Path(folder)):
                        print(f"verified  {line}")
                except (PinError, httpx.HTTPError, TimeoutError) as exc:
                    failed += 1
                    print(f"FAILED    {tool.name}: {exc}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main(sys.argv[1:])))
