"""Supply chain (ADR 0073): which images run, whether they are signed by someone you trust,
what is inside them (SBOM), and what their makers say does not affect them (VEX).

Images come from the pods running now, with the digest the node pulled. Signatures are verified
by the pinned Cosign (ADR 0072) against the signers an admin saved; without one nothing is called
"signed". KubeiQ reads: it signs nothing, pushes nothing and blocks nothing.
"""

import asyncio
import json
import re
import tempfile
import time
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from kubernetes.client import ApiClient
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from kubeiq.core.k8s import get_json
from kubeiq.db.models import DEFAULT_ORG, SupplyCheck, SupplySigner, VexStatement
from kubeiq.investigations.models import UtcDatetime
from kubeiq.products.security import registry_access, runner, tools
from kubeiq.products.security.models import Vulnerability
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
SETTLED: frozenset[str] = frozenset({"not_affected", "fixed"})
_STATUSES: dict[str, VexStatus] = {
    "not_affected": "not_affected",
    "fixed": "fixed",
    "under_investigation": "under_investigation",
    "affected": "affected",
}


class SupplyError(ValueError):
    """Shown to the user as it is."""


# --- images ------------------------------------------------------------------------------------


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


def signers_for(image: str, all_signers: Sequence[SupplySigner]) -> list[SupplySigner]:
    """The signers whose ``images`` this repository is, or is under."""
    repo = repository(image)
    found = []
    for signer in all_signers:
        scope = signer.images.rstrip("*")
        wanted = scope if scope.endswith("/") else repository(scope)
        if repo == wanted or repo.startswith(wanted.rstrip("/") + "/"):
            found.append(signer)
    return found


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
    with tempfile.TemporaryDirectory(prefix="kubeiq-cosign-") as folder:
        work = Path(folder)
        (work / "home").mkdir()
        env = {"PATH": "/usr/bin:/bin", "HOME": str(work / "home"), "TMPDIR": str(work)}
        env |= registry_access.prepare(list(logins), work)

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
    binary = tools.resolve("trivy") or await tools.install("trivy")
    with tempfile.TemporaryDirectory(prefix="kubeiq-sbom-") as folder:
        work = Path(folder)
        (work / "home").mkdir()
        env = {"PATH": "/usr/bin:/bin", "HOME": str(work / "home"), "TMPDIR": str(work)}
        env |= registry_access.prepare(list(logins), work)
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
    product: str  # an image reference or a package URL (pkg:oci/…); "" means every product
    status: VexStatus
    justification: str | None = None
    note: str | None = None


def _product(raw: Any) -> str:
    if isinstance(raw, str):
        return raw
    if isinstance(raw, dict):
        if raw.get("@id"):
            return str(raw["@id"])
        identifiers = raw.get("identifiers") or {}
        return str(identifiers.get("purl") or "")
    return ""


def parse_vex(data: bytes) -> tuple[str, str, list[Statement]]:
    """An OpenVEX document: its id, its author and its statements. Anything else is refused."""
    if len(data) > MAX_VEX_BYTES:
        raise SupplyError("A VEX document can be 2 MB at most")
    try:
        doc = json.loads(data)
    except ValueError as exc:
        raise SupplyError("That is not JSON") from exc
    if not isinstance(doc, dict) or "openvex" not in str(doc.get("@context") or ""):
        raise SupplyError("That is not an OpenVEX document (its @context names no OpenVEX)")
    statements: list[Statement] = []
    for raw in (doc.get("statements") or [])[:MAX_STATEMENTS]:
        if not isinstance(raw, dict):
            continue
        vulnerability = raw.get("vulnerability") or {}
        names = (
            [vulnerability]
            if isinstance(vulnerability, str)
            else [vulnerability.get("name"), *(vulnerability.get("aliases") or [])]
        )
        status = _STATUSES.get(str(raw.get("status") or ""))
        if status is None:
            continue
        products = [_product(p) for p in raw.get("products") or []] or [""]
        note = raw.get("impact_statement") or raw.get("action_statement") or raw.get("status_notes")
        for name in names:
            if not name:
                continue
            for product in products:
                statements.append(
                    Statement(
                        vulnerability=str(name)[:64],
                        product=product[:500],
                        status=status,
                        justification=str(raw.get("justification") or "")[:100] or None,
                        note=str(note)[:500] if note else None,
                    )
                )
    if not statements:
        raise SupplyError("The document has no statement KubeiQ can use")
    return str(doc.get("@id") or "")[:300], str(doc.get("author") or "")[:200], statements


def covers(product: str, image: str) -> bool:
    """Whether a statement's product is this image. A package URL names the image by its last
    name and, when it has one, its registry; a digest in both must be the same."""
    if not product:
        return True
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
        return repo.rsplit("/", 1)[-1] == name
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
