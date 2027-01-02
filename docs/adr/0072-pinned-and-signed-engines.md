# 0072 — Every embedded engine is pinned by digest, and its signature is verified when it is pinned

- **Status:** Accepted
- **Date:** 2026-12-31
- **Extends:** ADR 0016 (security scanners), ADR 0035 (kube-bench by digest)

## Context
KubeiQ runs other people's programs: Trivy, Kubescape, and now Cosign. It also names images that
an admin installs for it (kube-bench).

In March 2026 Trivy's own release channel was compromised (CVE-2026-33634). A malicious `trivy`
binary was published for about three hours on 2026-03-19, release tags of its GitHub Action were
force-pushed, and container images tagged `0.69.4`, `0.69.5`, `0.69.6` and `latest` exposed CI
secrets for days. Everyone who fetched "the current release" or a tag ran the attacker's code.
A scanner is a good target: it is given registry credentials and a view of the whole cluster.

ADR 0016 already pins Trivy and Kubescape by SHA-256. This ADR makes that a rule for everything
KubeiQ embeds, adds the publisher's signature, and says where each check happens.

## Decision
1. **Nothing runs that is not pinned in the code by SHA-256.** Every program KubeiQ downloads is
   listed in `products/security/tools.py` with its version and the digest of the download for each
   platform. An install compares the download with that digest and stops on any difference. There
   is no "latest", no version range, and no platform without a pin.
2. **Never from PATH, never from a tag.** A program found on the machine is not used. An image
   KubeiQ's manifests name for someone else's engine must be given as `name@sha256:<digest>`
   (kube-bench, ADR 0035); a tag is refused.
3. **The signature is verified when the pin is made.** `python -m kubeiq.products.security.pins`
   downloads every pinned file, checks its digest, and has Cosign verify the publisher's Sigstore
   signature: the certificate must name the publisher's own release workflow at exactly that
   version's tag (Trivy, Kubescape) or its release account (Cosign). Whoever changes a pin runs
   it, and CI runs it when `tools.py` changes. A pin that fails is not merged.
4. **The digest, not the signature, is the runtime gate.** After the pin is made, the bytes cannot
   change without the digest changing, whatever happens to the publisher's account, the release
   page or a mirror. Verifying the signature again on every install would add a network dependency
   on Sigstore's services to every air-gapped install and protect against nothing the digest does
   not.
5. **A release waits 14 days before it is pinned.** `released` and `pinned` are recorded per
   program and a test refuses a shorter gap. The malicious Trivy release was found within hours;
   two weeks is the margin.
6. **Cosign is held to the same rule.** It is pinned by digest for four platforms, checked against
   its release's signed bundles, and installed on first use, only when an admin sets up signature
   verification. It verifies the other pins, and the next version of itself.
7. **Each result says which version made it.** A scan stores the scanner versions that ran, and
   the page shows them (already true since ADR 0016).
8. **Binaries an admin provides** (`KUBEIQ_TRIVY_PATH`, `KUBEIQ_KUBESCAPE_PATH`,
   `KUBEIQ_COSIGN_PATH`) are the admin's to verify. KubeiQ runs them as given.
9. **The isolation stays.** A pinned scanner still runs behind the read-only proxy with a
   throwaway home, registry logins scoped to their own host, and no path to Secrets (ADR 0016,
   0032). Pinning lowers the chance of running bad code; isolation limits what it could reach.

## Revised 2026-12-31, after an independent review
- **The file that runs is checked, not only the download.** Before every use KubeiQ hashes the
  installed binary again (only when its size or time changed) and compares it: Cosign, which is
  its own download, with the digest pinned in the code; Trivy and Kubescape, which come out of
  an archive, with the digest written beside them when the verified archive was unpacked. A
  binary that does not match is installed again, never run. Someone who can rewrite both a
  binary and the file beside it is not stopped by this: pinning the unpacked binaries' digests
  in the code as well would, and is the next step.
- **CI runs the verifier** when a pin changes: `.github/workflows/pins.yml`.

## Revised again 2026-12-31, after the second round of that review
- **The unpacked programs are pinned in the code too.** `tools.py` holds, beside the digest of
  each Trivy and Kubescape archive, the digest of the program inside it. That is what the
  installed file is held to before every use, and what an install compares the unpacked
  program with. The file that was written beside the binary is gone: nothing on disk says
  what the binary should be. An existing install is not downloaded again when it matches.
- `pins.py` unpacks every verified archive and compares the program with its pin, so the two
  digests cannot drift apart. The workflow's actions are pinned by commit.

## Consequences
- Updating a scanner is a reviewed code change: new version, new digests, `released`, `pinned`,
  a green `pins` run, parser tests.
- `tests/test_pins.py` fails when a program lacks a platform, a digest, a signer, or the 14 days,
  and when a served manifest names an image without a digest.
- The verifier needs the network and Sigstore's services, so it is not part of `make check`.
  The CI job that runs it on changes to `tools.py` is still to be added to the workflow.
- Trivy's vulnerability database and Kubescape's framework files are data, downloaded at scan
  time from their publishers and not pinned: a fixed database would miss every new CVE. They are
  parsed as data by a scanner that cannot write to the cluster or read Secrets.
- **Verified on 2026-12-31:** `pins` ran against all twelve downloads (Trivy 0.75.0, Kubescape
  4.0.15 and Cosign 3.1.7, each for Linux and macOS on amd64 and arm64). Every digest matched and
  every signature was made by the publisher's release identity for that version.
