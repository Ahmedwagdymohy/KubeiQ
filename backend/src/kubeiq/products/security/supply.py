"""Supply chain (ADR 0073): which images run, whether they are signed by someone you trust,
what is inside them (SBOM), and what their makers say does not affect them (VEX).

Images come from the pods running now, with the digest the node pulled. Signatures are verified
by the pinned Cosign (ADR 0072) against the signers an admin saved; without one nothing is called
"signed". KubeiQ reads: it signs nothing, pushes nothing and blocks nothing.
"""

import asyncio
import contextlib
import ipaddress
import json
import re
import tempfile
import time
from collections.abc import Iterator, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Literal

from kubernetes.client import ApiClient
from pydantic import BaseModel, Field, ValidationError, field_validator
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from kubeiq.core.config import get_settings
from kubeiq.core.egress_gate import EgressGate
from kubeiq.core.k8s import get_json
from kubeiq.db.models import DEFAULT_ORG, SupplyCheck, SupplySigner, VexStatement
from kubeiq.investigations.models import UtcDatetime
from kubeiq.products.security import registry_access, runner, tools
from kubeiq.products.security.models import SETTLED, Vulnerability
from kubeiq.settings.registries import Credential

PAGE = 500
MAX_PODS = 5000
MAX_IMAGES = 300  # verified in one go
VERIFY_SECONDS = 90
SBOM_SECONDS = 600
MAX_SBOM_BYTES = 50 * 1024 * 1024
MAX_VEX_BYTES = 2 * 1024 * 1024
MAX_STATEMENTS = 5000
PARALLEL = 3

# A reference Cosign or Trivy is given: it comes from a pod spec, so from anyone who may make one.
_IMAGE = re.compile(r"[a-z0-9][a-zA-Z0-9._:/@-]{0,499}")
_DIGEST = re.compile(r"sha256:[0-9a-f]{64}")
SbomFormat = Literal["cyclonedx", "spdx-json"]
# other_digest: the tag is signed, the digest that runs is not (ADR 0073, point 3).
State = Literal["verified", "unsigned", "other_digest", "untrusted", "no_signer", "unreadable"]
VexStatus = Literal["not_affected", "fixed", "under_investigation", "affected"]
# The statuses that say "this needs nothing from you here".
_STATUSES: dict[str, VexStatus] = {
    "not_affected": "not_affected",
    "fixed": "fixed",
    "under_investigation": "under_investigation",
    "affected": "affected",
}


class SupplyError(ValueError):
    """Shown to the user as it is."""


# --- images ------------------------------------------------------------------------------------


HERE = "It is in a registry on the node itself, which KubeiQ Cloud cannot reach"


def repository(image: str) -> str:
    """``nginx:1.27`` and ``docker.io/library/nginx@sha256:…`` are the same repository."""
    name = image.split("@", 1)[0]
    last = name.rsplit("/", 1)[-1]
    if ":" in last:
        name = name[: len(name) - len(last)] + last.split(":", 1)[0]
    parts = name.split("/")
    if len(parts) == 1:
        return f"docker.io/library/{name}"
    if "." not in parts[0] and ":" not in parts[0] and parts[0] != "localhost":
        return f"docker.io/{name}"
    return name.replace("index.docker.io/", "docker.io/", 1)


def here(image: str) -> bool:
    """Whether an image names a registry on this very machine. Programs never use a proxy for
    those, so in KubeiQ Cloud the gate would not see them."""
    host = repository(image).split("/", 1)[0].lower()
    name = host[1:].split("]", 1)[0] if host.startswith("[") else host.split(":", 1)[0]
    name = name.rstrip(".")
    if name == "localhost" or name.endswith(".localhost"):
        return True
    try:
        address = ipaddress.ip_address(name)
    except ValueError:
        return False
    mapped = getattr(address, "ipv4_mapped", None) or address
    return bool(mapped.is_loopback or mapped.is_unspecified)


def digest_of(text: str) -> str | None:
    found = _DIGEST.search(text or "")
    return found.group(0) if found else None


class RunningImage(BaseModel):
    image: str  # as the pod spec names it
    digest: str | None = None  # what the node pulled
    pinned: bool = False  # the spec names a digest, so it cannot change under the same name
    namespaces: list[str] = []
    pods: int = 0

    @property
    def reference(self) -> str:
        """What to verify: the bytes that run, when known."""
        return f"{repository(self.image)}@{self.digest}" if self.digest else self.image


def running(api: ApiClient, namespaces: set[str] | None = None) -> list[RunningImage]:
    """The images of running pods, within ``namespaces`` (None: the whole cluster)."""
    found: dict[str, RunningImage] = {}
    token, seen = "", 0
    while seen < MAX_PODS:
        query = [("limit", str(PAGE))] + ([("continue", token)] if token else [])
        page = get_json(api, "/api/v1/pods", query)
        for pod in page.get("items") or []:
            seen += 1
            namespace = str((pod.get("metadata") or {}).get("namespace") or "")
            if namespaces is not None and namespace not in namespaces:
                continue
            status = pod.get("status") or {}
            pulled = {
                str(s.get("name")): digest_of(str(s.get("imageID") or ""))
                for key in ("containerStatuses", "initContainerStatuses")
                for s in status.get(key) or []
            }
            spec = pod.get("spec") or {}
            for container in (spec.get("containers") or []) + (spec.get("initContainers") or []):
                image = str(container.get("image") or "")
                if not image:
                    continue
                digest = digest_of(image) or pulled.get(str(container.get("name")))
                row = found.setdefault(f"{image} {digest}", RunningImage(image=image))
                row.digest = digest
                row.pinned = digest_of(image) is not None
                row.pods += 1
                if namespace not in row.namespaces:
                    row.namespaces.append(namespace)
        token = (page.get("metadata") or {}).get("continue") or ""
        if not token:
            break
    return sorted(found.values(), key=lambda r: (r.image, r.digest or ""))


# --- signers -----------------------------------------------------------------------------------


class SignerIn(BaseModel):
    """Whose signature counts, and for which images. Either a public key, or the identity in a
    keyless (Sigstore) certificate. Neither is a secret."""

    name: str = Field(min_length=1, max_length=80)
    images: str = Field(min_length=1, max_length=300)  # a repository, or the start of one
    public_key: str | None = Field(default=None, max_length=8000)
    identity: str | None = Field(default=None, max_length=500)
    issuer: str | None = Field(default=None, max_length=300)
    # Off only for signatures made without the public transparency log.
    transparency_log: bool = True

    @field_validator("name", "images", "identity", "issuer")
    @classmethod
    def _one_line(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = value.strip()
        if not value or any(c in value for c in "\r\n\0") or value.startswith("-"):
            raise ValueError("One line, not starting with a dash")
        return value

    def checked(self) -> "SignerIn":
        if bool(self.public_key) == bool(self.identity):
            raise SupplyError("Give a public key, or an identity with its issuer, not both")
        if self.public_key:
            key = self.public_key.strip()
            if not key.startswith("-----BEGIN PUBLIC KEY-----") or "PRIVATE" in key:
                raise SupplyError("That is not a public key in PEM form")
            self.public_key = key + "\n"
            self.issuer = None
        elif not (self.issuer or "").startswith("https://"):
            raise SupplyError("An identity needs its issuer, such as https://accounts.google.com")
        return self


class SignerOut(SignerIn):
    id: str
    created_by: str
    created_at: UtcDatetime


async def signers(session: AsyncSession) -> list[SupplySigner]:
    query = select(SupplySigner).where(SupplySigner.org_id == DEFAULT_ORG)
    return list((await session.execute(query.order_by(SupplySigner.name))).scalars())


def in_scope(scope: str, image: str) -> bool:
    """Whether a signer's ``images`` covers this image. Three forms, and nothing else:

    - ``*``: every image
    - a registry or a folder (``ghcr.io``, ``ghcr.io/acme``, ``ghcr.io/acme/``, ``ghcr.io/acme/*``):
      every repository under it, at a ``/`` boundary, so ``ghcr.io/acme`` is not ``ghcr.io/acme-x``
    - a repository (``ghcr.io/acme/web``): that one
    """
    scope = scope.strip()
    if scope == "*":
        return True
    wanted = scope.removesuffix("*").rstrip("/")
    if not wanted:
        return False
    repo = repository(image)
    host = wanted.split("/", 1)[0]
    if "/" not in wanted and ("." in host or ":" in host or host == "localhost"):
        return repo.startswith(wanted + "/")  # a bare registry
    full = repository(wanted)
    return repo == full or repo.startswith(full + "/")


def signers_for(image: str, all_signers: Sequence[SupplySigner]) -> list[SupplySigner]:
    """The signers whose ``images`` this repository is, or is under."""
    return [signer for signer in all_signers if in_scope(signer.images, image)]


def verify_command(binary: Path, signer: SupplySigner, reference: str, key: Path) -> list[str]:
    command = [str(binary), "verify", "--output", "json"]
    if signer.public_key:
        command += ["--key", str(key)]
    else:
        command += [
            "--certificate-identity",
            signer.identity or "",
            "--certificate-oidc-issuer",
            signer.issuer or "",
        ]
    if not signer.transparency_log:
        command += ["--insecure-ignore-tlog=true"]
    return [*command, "--", reference]


def read_refusal(stderr: str) -> tuple[State, str]:
    """Why Cosign said no, in the three ways that matter to a reader."""
    text = stderr.lower()
    if "no signatures found" in text or "no matching attestations" in text:
        return "unsigned", "It has no signature"
    if (
        "no matching signatures" in text
        or "none of the expected identities matched" in text
        or "invalid signature" in text
        or "failed to verify" in text
    ):
        return "untrusted", "It is signed, but not by a signer you trust for it"
    lines = [line.strip() for line in stderr.strip().splitlines() if line.strip()]
    return "unreadable", (" ".join(lines[-2:])[-300:] or "Cosign could not read it")


class Check(BaseModel):
    image: str
    digest: str | None = None
    state: State
    signer: str | None = None
    detail: str | None = None
    checked_at: UtcDatetime


async def verify_one(
    binary: Path,
    image: RunningImage,
    trusted: Sequence[SupplySigner],
    env: dict[str, str],
    work: Path,
    logins: Sequence[Credential],
) -> Check:
    now = datetime.now(UTC)
    base = {"image": image.image, "digest": image.digest, "checked_at": now}
    mine = signers_for(image.image, trusted)
    if not mine:
        return Check(**base, state="no_signer", detail="No signer is saved for this repository")
    if not _IMAGE.fullmatch(image.reference):
        return Check(**base, state="unreadable", detail="Its name cannot be given to Cosign")
    if get_settings().hosted and here(image.image):
        return Check(**base, state="unreadable", detail=HERE)
    worst: tuple[State, str] = ("unsigned", "It has no signature")
    order: list[State] = ["unsigned", "unreadable", "untrusted"]
    for signer in mine:
        key = work / f"{signer.id}.pub"
        if signer.public_key and not key.exists():
            key.write_text(signer.public_key)
        try:
            code, stderr = await runner.run_process(
                verify_command(binary, signer, image.reference, key), env, VERIFY_SECONDS
            )
        except TimeoutError:
            code, stderr = 1, "Took too long"
        if code == 0:
            return Check(**base, state="verified", signer=signer.name)
        refusal = read_refusal(registry_access.scrub(stderr, list(logins)))
        if order.index(refusal[0]) >= order.index(worst[0]):
            worst = refusal
    if worst[0] == "unsigned" and image.digest and "@" not in image.image:
        name = await _tag_signer(binary, image.image, mine, env, work)
        if name:
            return Check(
                **base,
                state="other_digest",
                signer=name,
                detail="The tag is signed, but the pod runs a different digest: the image was "
                "loaded onto the node, or the tag has moved",
            )
    return Check(**base, state=worst[0], detail=worst[1])


async def _tag_signer(
    binary: Path, tagged: str, mine: Sequence[SupplySigner], env: dict[str, str], work: Path
) -> str | None:
    """Who signed what the tag names today, asked only when the running digest has no signature.
    It never makes an image "verified": the signature is for other bytes than the ones running."""
    for signer in mine:
        try:
            code, _ = await runner.run_process(
                verify_command(binary, signer, tagged, work / f"{signer.id}.pub"),
                env,
                VERIFY_SECONDS,
            )
        except TimeoutError:
            continue
        if code == 0:
            return signer.name
    return None


@contextlib.contextmanager
def _way_out() -> Iterator[dict[str, str]]:
    """What a program needs in its environment to reach a registry. In KubeiQ Cloud that is the
    gate the scanners use too: an image is named by whoever runs a pod, and may name an address
    inside the hosting network (ADR 0085)."""
    if not get_settings().hosted:
        yield {}
        return
    with EgressGate() as gate:
        yield gate.environment()


async def verify(
    images: Sequence[RunningImage],
    trusted: Sequence[SupplySigner],
    logins: Sequence[Credential] = (),
) -> list[Check]:
    """Verify each image's signature with Cosign, a few at a time. Installs Cosign on first use."""
    if not trusted:
        raise SupplyError("Save a signer first: without one no signature can be trusted")
    binary = tools.resolve("cosign") or await tools.install("cosign")
    gate = asyncio.Semaphore(PARALLEL)
    with tempfile.TemporaryDirectory(prefix="kubeiq-cosign-") as folder, _way_out() as way_out:
        work = Path(folder)
        (work / "home").mkdir()
        env = {"PATH": "/usr/bin:/bin", "HOME": str(work / "home"), "TMPDIR": str(work)}
        env |= registry_access.prepare(list(logins), work) | way_out

        async def one(image: RunningImage) -> Check:
            async with gate:
                return await verify_one(binary, image, trusted, env, work, logins)

        return list(await asyncio.gather(*(one(i) for i in images[:MAX_IMAGES])))


async def remember(session: AsyncSession, cluster_id: str, checks: Sequence[Check]) -> None:
    """Keep the last answer per image of the cluster."""
    await session.execute(
        delete(SupplyCheck).where(
            SupplyCheck.org_id == DEFAULT_ORG, SupplyCheck.cluster_id == cluster_id
        )
    )
    seen: set[str] = set()
    for check in checks:
        key = f"{check.image} {check.digest}"
        if key in seen:
            continue
        seen.add(key)
        session.add(
            SupplyCheck(
                cluster_id=cluster_id,
                image=check.image[:500],
                digest=check.digest,
                state=check.state,
                signer=check.signer,
                detail=check.detail,
                checked_at=check.checked_at,
            )
        )
    await session.commit()


async def remembered(session: AsyncSession, cluster_id: str) -> dict[str, Check]:
    query = select(SupplyCheck).where(
        SupplyCheck.org_id == DEFAULT_ORG, SupplyCheck.cluster_id == cluster_id
    )
    return {
        f"{row.image} {row.digest}": Check.model_validate(row, from_attributes=True)
        for row in (await session.execute(query)).scalars()
    }


# --- SBOM --------------------------------------------------------------------------------------


def sbom_command(binary: Path, reference: str, form: SbomFormat, output: Path) -> list[str]:
    return [
        str(binary),
        "image",
        "--format",
        form,
        "--image-src",
        "remote",  # from its registry, never a local Docker daemon
        "--cache-dir",
        str(runner.cache_dir("trivy")),
        "--timeout",
        f"{SBOM_SECONDS // 60}m",
        "--quiet",
        "--output",
        str(output),
        "--",
        reference,
    ]


async def sbom(reference: str, form: SbomFormat, logins: Sequence[Credential] = ()) -> bytes:
    """The software bill of materials of one image, made by the pinned Trivy from its layers."""
    if not _IMAGE.fullmatch(reference):
        raise SupplyError("That image name cannot be read")
    if get_settings().hosted and here(reference):
        raise SupplyError(HERE)
    binary = tools.resolve("trivy") or await tools.install("trivy")
    with tempfile.TemporaryDirectory(prefix="kubeiq-sbom-") as folder, _way_out() as way_out:
        work = Path(folder)
        (work / "home").mkdir()
        env = {"PATH": "/usr/bin:/bin", "HOME": str(work / "home"), "TMPDIR": str(work)}
        env |= registry_access.prepare(list(logins), work) | way_out
        output = work / "sbom.json"
        command = sbom_command(binary, reference, form, output)
        command[-2:-2] = registry_access.arguments(list(logins))
        started = time.monotonic()
        try:
            code, stderr = await runner.run_process(command, env, SBOM_SECONDS + 30)
        except TimeoutError as exc:
            minutes = round((time.monotonic() - started) / 60)
            raise SupplyError(f"Reading the image took longer than {minutes} minutes") from exc
        if code != 0 or not output.is_file():
            stderr = registry_access.scrub(stderr, list(logins))
            lines = [line.strip() for line in stderr.strip().splitlines() if line.strip()]
            raise SupplyError(" ".join(lines[-2:])[-400:] or "Trivy could not read the image")
        if output.stat().st_size > MAX_SBOM_BYTES:
            raise SupplyError("The SBOM is larger than 50 MB")
        return output.read_bytes()


# --- VEX ---------------------------------------------------------------------------------------


class Statement(BaseModel):
    """One line of an OpenVEX document: what its author says about one vulnerability in one
    product."""

    vulnerability: str
    product: str  # an image reference or a package URL (pkg:oci/…); never empty
    status: VexStatus
    justification: str | None = None
    note: str | None = None


MAX_VEX_DEPTH = 12
MAX_PRODUCTS = 200


def _depth(data: bytes) -> int:
    """How deep the brackets of a JSON text go, without parsing it. Brackets inside strings count
    too, which only makes the answer more careful."""
    deepest = now = 0
    for byte in data:
        if byte in b"[{":
            now += 1
            deepest = max(deepest, now)
        elif byte in b"]}":
            now -= 1
    return deepest


class _VexName(BaseModel):
    name: str | None = Field(default=None, max_length=200)
    aliases: list[Annotated[str, Field(max_length=200)]] = Field(
        default_factory=list, max_length=50
    )


class _VexProduct(BaseModel):
    id: str | None = Field(default=None, alias="@id", max_length=2000)
    identifiers: dict[str, str] = Field(default_factory=dict)

    @property
    def named(self) -> str:
        """The image this product is, or "" when it names it in a way KubeiQ cannot match (a CPE,
        a hash). Such a product is left out: it must never come to mean every image."""
        return (self.id or self.identifiers.get("purl") or "").strip()


class _VexStatement(BaseModel):
    vulnerability: _VexName | Annotated[str, Field(max_length=200)]
    status: str = Field(max_length=40)
    products: list[_VexProduct | Annotated[str, Field(max_length=2000)]] = Field(
        default_factory=list, max_length=MAX_PRODUCTS
    )
    justification: str | None = Field(default=None, max_length=200)
    impact_statement: str | None = None
    action_statement: str | None = None
    status_notes: str | None = None


class _VexDocument(BaseModel):
    context: str = Field(alias="@context", max_length=300)
    id: str = Field(default="", alias="@id")
    author: str = ""
    statements: list[_VexStatement] = Field(max_length=MAX_STATEMENTS)


def parse_vex(data: bytes) -> tuple[str, str, list[Statement]]:
    """An OpenVEX document: its id, its author and its statements. Anything else is refused.

    A statement lowers vulnerabilities for everyone, so it counts only for products KubeiQ can
    match to an image. One without products is refused; a product that cannot be matched is
    left out."""
    if len(data) > MAX_VEX_BYTES:
        raise SupplyError("A VEX document can be 2 MB at most")
    if _depth(data) > MAX_VEX_DEPTH:
        raise SupplyError("That is not an OpenVEX document: it is nested too deeply")
    try:
        raw = json.loads(data)
    except (ValueError, RecursionError) as exc:
        raise SupplyError("That is not JSON") from exc
    if not isinstance(raw, dict) or "openvex" not in str(raw.get("@context") or ""):
        raise SupplyError("That is not an OpenVEX document (its @context names no OpenVEX)")
    try:
        doc = _VexDocument.model_validate(raw)
    except ValidationError as exc:
        first = exc.errors()[0]
        where = ".".join(str(step) for step in first["loc"])
        raise SupplyError(f"That is not a valid OpenVEX document: {where}: {first['msg']}") from exc
    statements: list[Statement] = []
    for number, item in enumerate(doc.statements, start=1):
        status = _STATUSES.get(item.status)
        if status is None:
            continue
        if not item.products:
            raise SupplyError(
                f"Statement {number} names no product. KubeiQ takes a statement only for the "
                "images it names"
            )
        named = item.vulnerability
        names = [named] if isinstance(named, str) else [named.name, *named.aliases]
        products = [p if isinstance(p, str) else p.named for p in item.products]
        note = item.impact_statement or item.action_statement or item.status_notes
        for name in names:
            if not name:
                continue
            for product in products:
                if not product.strip():
                    continue  # not an image KubeiQ can match: never "every image"
                statements.append(
                    Statement(
                        vulnerability=name[:64],
                        product=product.strip()[:500],
                        status=status,
                        justification=(item.justification or "")[:100] or None,
                        note=note[:500] if note else None,
                    )
                )
    if not statements:
        raise SupplyError(
            "The document has no statement KubeiQ can use: it needs a known status and a "
            "product named as an image or a package URL (pkg:oci/...)"
        )
    return doc.id[:300], doc.author[:200], statements


def covers(product: str, image: str) -> bool:
    """Whether a statement's product is this image. A package URL names the image by its
    repository (``repository_url``); a digest in both must be the same. One that gives only a
    last name ("pkg:oci/nginx") says nothing about whose nginx it is: it counts only for the
    image with the very digest it names."""
    if not product.strip():
        return False  # a statement for no product in particular is a statement for none
    product = product.replace("%3A", ":").replace("%3a", ":")  # a package URL writes sha256%3A
    theirs, ours = digest_of(product), digest_of(image)
    if theirs and ours and theirs != ours:
        return False
    if product.startswith("pkg:"):
        if not product.startswith("pkg:oci/"):
            return False  # a library: KubeiQ matches whole images only
        body, _, qualifiers = product[len("pkg:oci/") :].partition("?")
        name = body.split("@", 1)[0].lower()
        repo = repository(image)
        for qualifier in qualifiers.split("&"):
            key, _, value = qualifier.partition("=")
            if key == "repository_url":
                return repository(value.replace("%2F", "/").replace("%2f", "/")) == repo
        return bool(theirs) and theirs == ours and repo.rsplit("/", 1)[-1] == name
    return _IMAGE.fullmatch(product) is not None and repository(product) == repository(image)


async def statements(session: AsyncSession) -> list[VexStatement]:
    query = select(VexStatement).where(VexStatement.org_id == DEFAULT_ORG)
    return list((await session.execute(query.order_by(VexStatement.created_at))).scalars())


def apply_vex(
    vulnerabilities: list[Vulnerability], known: Sequence[VexStatement]
) -> list[Vulnerability]:
    """Mark each vulnerability its image's maker has spoken about, and move those that need
    nothing (not affected, fixed) after the rest. Nothing is removed."""
    by_id: dict[str, list[VexStatement]] = {}
    for statement in known:
        by_id.setdefault(statement.vulnerability.upper(), []).append(statement)
    for v in vulnerabilities:
        # The newest statement that covers the image wins.
        for statement in reversed(by_id.get(v.id.upper(), [])):
            if covers(statement.product, v.image):
                v.vex = statement.status
                v.vex_note = statement.note or statement.justification
                break
    return sorted(vulnerabilities, key=lambda v: v.vex in SETTLED)
