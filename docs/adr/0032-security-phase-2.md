# 0032 — Cluster Security reads coverage from cluster state and checks uploads in isolation

- **Status:** Accepted
- **Date:** 2026-12-25

## Context
Phase 2 of Cluster Security (docs/requirements/09) adds four things to ADR 0016: which workloads
network policies and mutual TLS cover, Gatekeeper's violations, a check of manifests before they
reach a cluster, and scans of images in private registries.

The first two need no scanner: the answer is in objects the read-only role can read. The last two
handle dangerous things. An uploaded file is hostile input to a large parser, and a registry
password is of use to anyone who gets it. Tried on this machine with Trivy 0.75.0:

- A Terraform file with `source = "../../mod"` made `trivy config` read files outside the folder it
  was told to scan, and one with a registry address made it download the module.
- `TRIVY_USERNAME` and `TRIVY_PASSWORD` were sent to every registry an image name points at.

## Decision

### Coverage from cluster state
1. **A platform package, `kubeiq/network`**, reads NetworkPolicies, Calico policies and Istio
   PeerAuthentications and says for each workload what limits its traffic, in each direction. Cluster
   Security makes findings from it and Cluster Map shows it as a layer; neither imports the other.
2. **"Not known" is an answer.** Kubernetes accepts policies whether or not the network plugin
   applies them, so KubeiQ names the plugin and says "applies", "does not apply" or "cannot tell".
   A policy it cannot read or fully evaluate (a missing permission, a failed read, a Calico rule on
   something outside the cluster's objects) makes workloads "not known", never open or safe.
3. **Old read-only roles keep working.** The role gains the Calico, Cilium, Istio and Gatekeeper
   kinds. With a role from before, a scan goes on and names what it could not read.
4. **Gatekeeper's own results are read** from the status of its constraints; KubeiQ runs no Rego.
   Gatekeeper lists a limited number of violations per rule, so the total count is shown beside them.

### Manifest check
5. **Trivy's configuration scan, and KubeLinter when an admin provides it.** Trivy covers Kubernetes
   YAML, Helm charts and Terraform with the pinned binary KubeiQ has already verified.
   KubeLinter runs when `KUBEIQ_KUBE_LINTER_PATH` names a binary. KubeiQ does not install it yet: a
   pin needs a checksum for each platform, taken from the release and checked, and there is none.
6. **Checkov is not used.** It is about 100 Python packages and 290 MB, so it would need its own
   interpreter and environment beside the backend's, updated on its own. More important, it can load
   and run Python named by its options, and it reads a configuration file from the folder it scans.
   Terraform is covered by Trivy's checks.
7. **The kernel confines the scanner** (`products/security/confine.py`), not its options. On Linux
   seccomp refuses every socket and Landlock limits files to the upload and a work folder, plus the system's
   shared libraries and its source of random numbers; on macOS the system sandbox does. Memory, processor time, file size and open files are limited. It gets no
   server environment and a PATH with nothing in it. When this cannot be set up, nothing is started:
   without Landlock (Linux before 5.13) Helm and Terraform are refused, and plain Kubernetes YAML,
   which cannot name a file, is still checked with the network closed.
8. **KubeiQ unpacks archives itself**: zip, tar and tar.gz. Paths that leave the folder, encrypted
   archives and repeated names refuse the upload. Links, devices and nested archives are left out and
   counted. Sizes are counted while reading, never taken from the archive. Limits: 5 MB uploaded,
   1 MB a file, 1,000 files, 20 MB together, 45 seconds, two checks at a time, 30 in 5 minutes a user.
9. **Nothing is kept or sent on.** Files are deleted after the check, results are not stored, and the
   source lines Trivy repeats are dropped before anything is returned. Messages pass through
   redaction. No model sees an upload.
10. **What was not checked is listed**, with the reason. A skipped file must not look clean.
11. **Cluster Manager offers the check** before an edit is applied, through
    `core/manifest_checks.py`: Security registers a checker at startup, Manager calls it. It shows
    what the edit adds apart from what was there. It is advice and never blocks a change.
12. **No Git repository as a source.** The server would fetch an address a user typed: that needs a
    pinned, checked address for every connection including redirects, and a Git client run on hostile
    data. Uploading the repository's ZIP gives the same result.

### Private registries
13. **Saved in Settings by admins**, one per host, encrypted and write-only, every change audited.
    The host is exact. Addresses image tools reach without encryption (localhost, `.local`, private
    IPs) are refused, and a new username needs its password entered again.
14. **Trivy gets them through a Docker credential helper** written for one scan. The configuration
    names the hosts, the helper script holds no secret, and the answers are only in Trivy's
    environment. So they are never on disk, a command line or in a log, and Kubescape does not get
    them. With a saved `ghcr.io` login, Trivy takes its own database from its other home only.
15. **KubeiQ still never reads the cluster's pull Secrets**; the proxy refuses them.
16. **Images that were not scanned are listed**, with "Needs credentials" where the registry said so.

## Consequences
- No cluster is touched by a manifest check, so any signed-in user may run one.
- A registry can send a client to a separate sign-in service (Docker Hub's is `auth.docker.io`), and
  the password goes to the service the registry names. That is how the protocol works; a registry
  that can be made to name another service has the password already.
- Anyone who may start a scan, or create pods in a scanned cluster, can learn the vulnerabilities of
  images the saved login can read. Admins should save a login that reads only what the clusters run.
- There is no "test this login" button: it would let an admin's browser make the server call any
  address. The next scan shows whether it works.
- Short-lived passwords (Amazon ECR's last 12 hours) must be entered again.
- The reader of KubeLinter's report has not been checked against a real report yet. Pin and test it before it is installed
  automatically.
