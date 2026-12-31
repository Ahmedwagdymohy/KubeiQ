# 0073 — Supply chain: signatures against signers you name, SBOMs on request, VEX that lowers but never hides

- **Status:** Accepted
- **Date:** 2026-12-31
- **Builds on:** ADR 0016 (scanners), ADR 0032 (registry credentials), ADR 0072 (pinned engines)

## Context
The EU Cyber Resilience Act makes an SBOM part of a product's file (fully from 2027-12-11) and
auditors ask where an image came from. Cluster Security already knows every image's
vulnerabilities. It did not know who signed an image, could not hand out an SBOM, and could not
take a maker's statement that a CVE does not affect their image.

## Decision
1. **A tab in Cluster Security, not a product.** *Supply chain* lists the images of the pods
   running now, with the digest each node pulled. It needs no scan.
2. **"Signed" means signed by a signer an admin saved.** A signer is a public key or a keyless
   identity with its issuer, for one repository or a path of repositories. Any signature at all
   proves nothing: an attacker can sign too. With no signer for a repository the answer is
   "no signer saved", never "signed" and never "not signed".
3. **Cosign verifies, on demand.** The pinned Cosign (ADR 0072) runs once per image against the
   pulled digest, not the tag, with a throwaway home and the saved registry logins scoped to their
   own hosts (ADR 0032). Answers: signed, not signed, signed by someone else, could not be checked.
   When the digest that runs has no signature but the tag does, the answer is "the tag is signed,
   not what runs", never "signed": the signature is for other bytes (an image loaded onto the
   node, or a tag that moved). Found on a kind cluster, whose preloaded images have their own digests.
   The last answer per image is kept. Verifying is for people who may investigate the whole
   cluster, like a scan, and is recorded.
4. **KubeiQ reports; it does not block.** Refusing unsigned images is an admission policy's job
   (Policy Management, ADR 0074). KubeiQ signs nothing and pushes nothing.
5. **SBOMs are made on request** by the pinned Trivy from the image's registry, as CycloneDX or
   SPDX, and downloaded. Only for an image that a pod the reader may see is running: the API can
   not be used to make KubeiQ fetch an arbitrary image. Nothing is stored.
6. **VEX is OpenVEX, uploaded by an admin.** A statement applies to an image when its product
   names that image (a reference or a `pkg:oci` package URL; a digest in both must agree).
   Vulnerabilities a statement settles (`not_affected`, `fixed`) are marked and moved to the end
   of the list. They are never removed, and the upload and removal of a document are audited,
   because a false VEX document is a way to hide a real problem.
7. **Image names are data.** A name comes from a pod spec, so from anyone who may create a pod.
   It is checked against a strict pattern and given to Cosign and Trivy after `--`.

## Revised 2026-12-31, after an independent review
- **A VEX statement counts only for images it names.** A product KubeiQ cannot match to an
  image (a CPE, a hash) is left out; a statement without products is refused. Before, such a
  product was stored empty and read as "every image". The document is validated as a whole,
  with limits on size and nesting, so a malformed one is refused with a sentence.
- **A signer's scope is one of three things**: `*`, a registry or folder (matched at a `/`), or
  one repository. The same rule the page describes.
- **An SBOM is asked for with a POST**, by a signed-in person, one at a time each and two in
  all, with no database connection held while the image is read. It was a link any reader or
  API token could follow, which started a pull of up to ten minutes.
- **A package URL without a repository names no image.** `pkg:oci/nginx` says a last name, not
  whose nginx. It counts only for the image with the very digest it carries; with
  `repository_url` it counts for that repository. Before, it matched any registry's `nginx`.

## Consequences
- Verifying needs the registries, and for keyless signatures Sigstore's public services. An
  air-gapped install can verify key-signed images with the transparency log check off.
- Statements about a library inside an image (`pkg:golang/…`) are stored but not applied:
  KubeiQ matches whole images. Trivy can apply those during a scan; that is a later step.
- Signature attestations (SLSA provenance) and SBOMs attached to an image are not read yet.
- **Not tried on a real registry**: Cosign's answers are read from its documented messages and
  tested with a stand-in. The first real run should confirm the wording of each refusal.
