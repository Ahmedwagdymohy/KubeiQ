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

## Phase 2: What Makes It Worth Choosing

- Detector Pack 2: new collectors for claims, Jobs, CronJobs, autoscalers, Ingresses, admission
  webhook configurations and cert-manager certificates (`collectors/listing.py`,
  `collectors/extras.py`), all read quietly so a cluster that forbids one kind still scans. New
  detectors: `admission`, `storage`, `autoscaling`, `ingress`, `evictions`, `dns`, `rbac`, and
  Job deadline and CronJob rules in `jobs`. The read-only role gained two rules (admission
  webhook configurations, cert-manager certificates).
- Eight new examples, 18 in the gate. The gate taught three things the unit tests could not:
  Kubernetes keeps events for an hour, so a detector that reads events must also check the
  present state or it reports a fixed problem (`_settled`); a pod that restarted before the fix
  counted as unhealthy long after it recovered (`_outlived_last_run`); and a "restart to retry"
  step after raising a quota deadlocks the rollout, because the restart needs room for one more
  pod. The retry step is now an annotation on the controller, which makes it try at once and
  changes nothing else.
- Gate result (run 5, kind, Kubernetes v1.37.0, no model): 37 passed. 18 of 18 root causes
  found, 17 fixes run as shown and the workload recovered, 1 (`failed-job.yaml`) runs only by
  design (the example cannot recover). `backend/tests/e2e/scorecard.py` writes the numbers to
  `website/src/data/scorecard.json`; none is typed by hand.
- Unit-tested only, no kind example: LimitRange, Pod Security, evictions, DNS failures,
  CronJobs, failed mounts, autoscaler at maximum or without metrics, certificates. TLS expiry
  is read from cert-manager only: Secret values are never read, so a certificate that
  cert-manager does not manage is not checked.
- Watch: `watch/` (scan loop, `watch_incidents`), `GET/PUT /api/v1/watch`,
  `GET /api/v1/incidents`, migration `0014`. Alerts for failing workloads are built from open
  incidents and go through the alert engine that already existed (cooldown, quiet hours,
  routing). Known limits: only critical incidents alert; with Watch off there are no workload
  alerts; one process only (no leader election, which is out of scope with multi-replica).
- Model budget: every call goes through `LiteLLMClient.complete`, which checks the daily cap
  and records usage (`model_usage`). No real model was called in this build: the budget and the
  Watch opt-in are tested with fakes.
- Evidence: `Diagnosis.proof` resolved from the evidence bundle, shown as Show Evidence.
- Not built in Phase 2: incidents on an Ingress, autoscaler or claim alone do not count in the
  workload health numbers (they appear in Cluster Doctor and Watch); the model column of the
  Scorecard (needs a paid model run); the Demo Cluster (stretch).
- Checks: backend 370 passed on SQLite and on Postgres 15; ruff, mypy clean; frontend `tsc`,
  ESLint, `next build` pass; Playwright smoke test and the screenshot tour pass on the new code;
  Evidence fold, token budget field and incident history checked by eye.

## Phase 3: Land the Two Branches

- Cluster Security was merged into the release branch in the worktree (four small conflicts),
  `0013` re-pointed onto `0011`, and the two code blockers from the plan fixed: the scan proxy
  no longer filters with a regex on the raw path. It passes only plain API paths (every segment
  made of plain characters; no encoding, no `.`/`..`, no empty segment), reads the resource from
  the path's structure and forwards the path it checked. 22 bypass spellings are tested.
  Reports are read and parsed off the event loop and capped at 200 MB. Result: 411 backend
  tests pass on SQLite and Postgres, the frontend type-checks, lints and builds, and a copy of
  the 0.3.0 database migrates `0004` to `0014` through `0011` with every row kept.
- The live checks then failed on the network: release downloads from GitHub ran at about
  20 KB/s. A live scan sat on "Installing trivy 0.75.0" for more than ten minutes, and the
  script that downloads the eight pinned archives to check their checksums did not finish one.
  Per the brief the merge is therefore **not on `release/0.4.0`**. It is kept as one merge commit
  on the local branch `release/0.4.0-security` (`76b841e`), one commit ahead of the website
  commit `63ae58b`.
- KubeiQ Agent: Go is not installed here, so the code was compiled in a `golang:1.24` container
  for the first time: `go vet` clean, `go test ./...` passes, the binary builds (`go.mod` needs
  Go 1.24; 1.23 refuses it). Nothing else of the matrix was run (image, kind with the API server
  unreachable, log follow, watch, exec, revoke, restarts, Caddy), and the known faults (close
  codes on restart, half-close, protocol check, image tag in the manifest) are not fixed. The
  Agent moves to 0.4.1. The branch is untouched.
- Migration numbers: `release/0.4.0` has `0010 -> 0013 -> 0014`; the security branch has
  `0010 -> 0011 -> 0013 -> 0014`. If 0.4.0 ships without Security, both late features must take
  numbers after `0014` instead of `0011`/`0012`, because installs will already be at `0014`.

## Phase 4: Tell People

- Two agents with disjoint files: the website (`website/**`, the waitlist issue form) and the
  docs (`docs/user/`, `SECURITY.md`, README, stale lines in the roadmap and architecture). Each
  checked its claims against the code; both results were reviewed here (website lint and build
  rerun, pages viewed at 1440px and 390px with no sideways overflow or page errors).
- The Scorecard is filled from gate run 5 by `backend/tests/e2e/scorecard.py`.
- Version set to 0.4.0 in the backend and the app. No tag, no merge, no deploy.
- Not done: new screenshots and the demo recording (the website still shows 0.3.0-era
  pictures); analytics (needs an outside service nobody chose); a comparison with named tools
  (needs a human check of their current docs); the Security product page and the Agent on the
  install page (both features are not on the branch).
- Final checks on `release/0.4.0`: backend format, lint, types and 370 tests; frontend lint and
  build; website lint and build. `make check` itself stops at the frontend step on this machine
  because `pnpm` is not on the PATH; the same commands were run through `corepack pnpm`.

## CI on PR #1

- Run 50874716103 was not green. `backend (sqlite)` failed on ruff `I001` in
  `backend/tests/test_redaction.py`: the test key constants added after the imports left two
  blank lines before their comment, and the import rule wants one. Fixed by removing the extra
  line; the constants still build the keys from parts. Ruff check, format check and the 49
  redaction tests pass locally.
- `Workers Builds: kubeiq` is a Cloudflare Git integration, separate from the Actions website
  job (which passes and deploys Pages only from `main`). It fails on `main` and `staging` too,
  since 2026-10-30, so the release branch did not cause it. The repository has no wrangler
  config and no root `package.json`, so there is nothing for a Workers build to deploy. The
  build log is only in the Cloudflare dashboard and was not read. Nothing was changed for it:
  the fix is to disconnect the repository from the `kubeiq` Worker in the dashboard (or point
  that build at `website/` on purpose).
- With the lint fixed, the `docker` job ran for the first time on this branch (it needs
  `backend` and `frontend`) and failed its scan: one fixable critical, CVE-2026-137199 in
  `cross-spawn` 7.0.6, inside the npm that ships in `node:22-alpine`. The runtime stage of
  `frontend/Dockerfile` only runs `node server.js`, so npm, npx, corepack and yarn are now
  removed from it. The rebuilt image starts and serves `/login`; the scan itself could not be
  run locally (Trivy could not download its database), so CI is the check.
