# 0045 — One small binary: the CLI, the kubectl plugin and local mode

- **Status:** Accepted
- **Date:** 2026-12-31
- **Extends:** ADR 0006 (one platform), 0017 (the Agent is Go, standard library only), 0030 (API tokens)

## Context
People meet a troubleshooting tool in a terminal, usually in the middle of an incident. The tools
this market compares us with are a single command (`k8sgpt analyze`, `kubectl ai`). KubeiQ could
only be reached through a browser, after a server install.

Two things were missing: a way to ask KubeiQ from the terminal, and a way to try KubeiQ without
a server.

## Decision
1. **A client, not a second product.** `kubeiq` (in `cli/`) talks to a KubeiQ server over the
   public API with an API token. It has no diagnosis logic of its own: the rules, the redaction,
   the access checks and the audit trail stay in one place. What the CLI prints is what the app
   shows, and it ends with the link to the same investigation in the app.
2. **Go, standard library only**, like the Agent. One static binary per platform, nothing to
   audit beyond our own code, no Python on the user's machine.
3. **The same binary is the kubectl plugin.** Called as `kubectl-kubeiq` it names itself
   `kubectl kubeiq` in its help and errors. Releases ship both names in one archive; Homebrew
   links one to the other and krew installs the plugin name.
4. **`diagnose` first.** `kubeiq diagnose` (a cluster), `-n shop` (a namespace) or `deploy/api`
   (one workload: the namespace is scanned and the answer is narrowed to that workload and what it
   affects). Text for people, `-o json` for scripts. Exit code 0 healthy, 1 problems found, 2 could
   not run, so it works as a deploy gate.
5. **The cluster is picked the way kubectl users expect**: `--cluster`, else the only cluster,
   else the one named like the current kubectl context. The CLI never reads credentials from the
   kubeconfig; it reads one line, `current-context`.
6. **Text from the cluster cannot drive the terminal.** Control characters are removed from
   everything printed.
7. **The token is handled like one.** `login` verifies it before saving, the file is readable by
   its owner only, redirects are never followed (a redirect must not carry the token to another
   host), and plain HTTP to another machine prints a warning.
8. **Local mode is the real product, not a lite one.** `kubeiq local` writes a small Docker
   Compose project (API, app, proxy; SQLite on a volume) under the user's config folder and
   starts the published images. It listens on `127.0.0.1` only, generates its own keys once, and
   shares the kubeconfig folder read-only. With no login saved, the other commands use the local
   KubeiQ. `local remove --yes` deletes only what the CLI wrote.
9. **Distribution**: GitHub release archives with checksums for Linux, macOS and Windows on amd64
   and arm64, built by `.github/workflows/cli.yml`; a Homebrew formula and a krew manifest are
   generated with each release for the tap and for krew-index.

## Consequences
- The CLI needs a KubeiQ to talk to. Local mode needs Docker. A mode with no server and no Docker
  (the rules compiled into the binary) would mean a second implementation of the product, and is
  not planned.
- `diagnose kind/name` scans a namespace and filters. A server-side focus would be faster on very
  large namespaces and can be added without changing the command.
- The Homebrew tap and the krew-index entry need the owner's accounts: the formula and manifest
  are generated, sending them is a manual step until those exist.

## Limits, stated plainly
- `diagnose`, `clusters`, `login` and the kubectl plugin name were run against a real KubeiQ and
  a kind cluster. `local` was not: the Docker on the build machine is a remote host, so the
  Compose project is covered by tests with a stand-in for Docker and has never been started by
  this command.
- Windows builds compile and are not run.
