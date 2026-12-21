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
- Must-fix 2 (`..` in Cluster Manager): group, resource and namespace are now strict DNS labels
  and a name may not be `.` or `..`, so no value can become a dot segment. The check lives in
  the one path builder every Manager call uses (list, get, delete, apply, exec). Discovery is not
  consulted on each request: with strict segments there is nothing left to traverse.
- Must-fix 3 (incident chat scope): the chat uses `ScopedTools` with the asker's namespaces; a
  scan of one namespace keeps the model inside it (node details stay allowed, a scan already
  collects them). Test: a viewer of `shop` asks for `kube-system` logs and gets refusals.
- Must-fix 5: `confidence: null`, a word or a list no longer raise; any crash in one AI incident
  falls back to its rule result.
- Must-fix 4 (redaction): wider names (`DB_PASS`, `*_KEY`, `AccountKey`, passphrase, DSN...),
  known token prefixes (Stripe, Google, GitLab, GitHub fine-grained, SendGrid...), quoted and
  whole-line values, an entropy check for unnamed random strings (hex is left alone: digests
  and UIDs matter to a diagnosis). Kubernetes field names such as `secretName` are no longer
  masked. `redact_messages` runs inside the LiteLLM client on every call. Event messages, pod
  status and termination messages are redacted at collection.
- Must-fix 6, 8, 11: migration `0013` (see the note on numbering below) widens
  `audit_events.username` to 254, adds `org_id` to `investigation_events`, `assistant_messages`,
  `auth_sessions` and `project_members`, and creates `alert_states`. The alert engine loads its
  state after a restart and saves it each round; a cluster it cannot see is unknown, so its
  workload alerts are kept, not resolved. The plan-limit alert is sent once.
- Decision 3: limit messages (users, projects, clusters, the alert) end with the waitlist
  address, one constant in `auth/plan.py`; `/api/v1/plan` returns it. The address is the
  pricing page's `#waitlist` section. **Open for Ahmed**: where the waitlist form posts.
- Must-fix 7 and 9: `allow_change` records a refused attempt before raising (action, target,
  "Refused: reason"). The Files routes accept `confirm`; the Files tab asks for the cluster
  name once per browser session (`use-production-confirm`).
- Must-fix 11: webhooks refuse loopback, link-local (cloud metadata) and, unless
  `KUBEIQ_ALLOW_PRIVATE_WEBHOOKS=true`, private addresses; redirects are not followed.
- Merged `fix/assistant-first-message` and `fix/sidebar-resources` (`--no-ff`).
- Must-fix 10: Next.js 16.4.2 to 16.4.6 in the app and the website; `pnpm audit` is clean after
  pinning two transitive `semver` versions. Lint and build pass for both.
- Python: `pip-audit` found advisories in `filelock`, `oauthlib`, `opentelemetry-api` and
  `pyasn1`. All four are upgraded; `filelock` needed `litellm` 1.106 to 1.114. Tests pass, but
  **no real model call was made with the new litellm** (no model is configured here).
- Migration numbering: `0011` and `0012` are reserved for Cluster Security and the Agent, as
  the brief requires. This branch's migrations start at `0013`, chained on `0010` until Phase 3
  re-points `0013` onto the last merged branch migration.
- Postgres: `KUBEIQ_TEST_DATABASE_URL` runs the same suite on Postgres (each test empties the
  database; `KUBEIQ_DATABASE_POOL=false` because tests share an engine across event loops).
  Run here against a local Postgres 15: all tests pass. CI gets a `postgres` matrix entry.
- Upgrade test: the real backup `backend/kubeiq.db.backup-v0.3.0` (SQLite, at revision `0004`)
  migrates to head with every row kept (34 investigations, 2 users, 46 activity entries) and
  `pragma integrity_check` ok. A Postgres database built at `0006` (the 0.3.0 head) with sample
  rows also migrates to head. Not tested: a real production Postgres dump (none exists here).
- CI: `backend` on SQLite and Postgres, new `e2e` (kind gate), `dependencies` (pip-audit, pnpm
  audit) and an image scan (Trivy) in `docker`. **None of this ran in GitHub Actions**: nothing
  is pushed. The commands were run locally where possible.
- Kind gate: three rules were added so that all ten examples get a real root cause with no
  model: an unresolved in-cluster hostname names the missing Service, an unknown crash quotes
  the line the app died on (and points at the ConfigMap it mounts), and a failed Job quotes its
  error and offers a re-run command. The gate found that `readiness-probe-failure.yaml` had a
  second fault (a `/healthz` path nginx does not serve); the example now has only the port fault.

## Phase 1: One Coherent App

- Foundation first (`7de5742`): shared `Dialog`/`Modal`/`Sheet`, `useConfirm`, toasts, states,
  `TimeAgo`, a global focus ring, error pages, and the health vocabulary: `kubeiq/health` and
  `GET /api/v1/fleet/health` count failing and degraded workloads from the detectors.
- The per-screen work ran as four parallel agents with disjoint files (shell and Overview;
  Doctor and Assistant; Map and Manager; Settings and Insights), each checked with `tsc` and
  ESLint, then verified together here.
- Verification: `tsc --noEmit`, `pnpm lint` and `pnpm build` pass. The Playwright smoke test
  (`frontend/e2e/smoke.spec.ts`: sign in, Welcome, scan, open an issue, open the object) passes
  locally against a kind cluster. A screenshot tour of ten screens in light and dark at 1440px
  and 500px was reviewed by eye and runs with no uncaught or hydration errors.
- The tour found the `/map` hydration mismatch from the plan: the shell had the clusters cached
  before the Map hydrated, so the client skipped the skeleton the server sent. Fixed with
  `useHydrated()`.
- Found by eye and fixed: Needs Attention showed the symptom ("FailedScheduling") instead of
  the root cause; the narrow breadcrumb began with a stray "/"; Welcome still said "upgrade to
  Pro" (now the waitlist link).
- Not done in Phase 1: the ELK layout in a web worker (could not be confirmed under Turbopack
  without risk; layout stays on the main thread); the Demo Cluster choice on Welcome (stretch);
  a per-namespace healthy count in the Overview ledger (the health endpoint returns unhealthy
  workloads and cluster totals only); cluster switching moved to Alt+1..9, which can still
  collide with browser tab shortcuts on Linux.
- CI: new `smoke` job (kind, API, app, Playwright). Not run in GitHub Actions (nothing pushed).
