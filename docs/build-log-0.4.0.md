# Build Log: 0.4.0

Running notes for the `release/0.4.0` branch, newest at the bottom. The summary lives in
`docs/build-report-0.4.0.md`.

## 2026-12-21

- Branch `release/0.4.0` created from `staging` (`bfb93ab`) in the worktree `/tmp/kq-040`. The
  plan is committed as `docs/next-release-plan.md`.
- Tools on this machine: uv, node 22, Docker 29, kind (cluster `kubeiq-dev`), kubectl, Postgres
  client and server binaries. Missing: `pnpm` (run through `corepack pnpm`), `go`, `helm`.
- The default kubectl context on this machine is a live GKE cluster. Every command in this build
  uses a kind-only kubeconfig (`/tmp/kq-kind.kubeconfig`); the live context is never used.
- Baseline on `staging`: 258 backend tests pass on SQLite.

### Phase 0

- Must-fix 1 (kubeconfig runs a command): upload and connect now refuse `exec`, `auth-provider`
  and file references (`client-key`, `client-certificate`, `tokenFile`, `certificate-authority`);
  `sanitize()` strips them again before the Kubernetes client loads a file, so files saved by
  0.3.0 are safe too. File references were added because `tokenFile` let an uploader send any
  server file (the master key, for one) to an address of their choice. Tests fail without the fix.
