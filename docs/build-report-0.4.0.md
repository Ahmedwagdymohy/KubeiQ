# Build Report: 0.4.0

Branch `release/0.4.0`, from `staging` (`bfb93ab`), 26 local commits. Nothing was pushed, merged
into `main` or `staging`, tagged or deployed. No branch, worktree or file outside the plan was
deleted. No live cluster was touched: every test ran on local kind clusters.

**Status: Phases 0, 1, 2 and 4 are built and committed. Phase 3 is not on the branch.** Cluster
Security is merged and fixed on a side branch but could not be verified live on this network; the
KubeiQ Agent moves to 0.4.1. 0.4.0 is not ready to release yet: see the checklist.

Running notes with the detail behind each line are in `docs/build-log-0.4.0.md`.

## What Was Built

### Phase 0: Stabilise Staging

- Must-fix 1 to 11 from the plan, each with tests: uploaded kubeconfigs cannot run programs or
  read server files; no `..` in Cluster Manager paths; incident chat and scans stay inside the
  asker's namespaces; wider redaction applied again at the single model call; a malformed model
  reply falls back to the rule result; no false "Resolved" alerts and alert state survives a
  restart; denied changes are audited; long emails sign in on Postgres; Files work on production
  clusters; Next.js upgraded in the app and the website; webhook addresses restricted; `org_id`
  on the four tables that lacked it (migration `0013`).
- The kind gate (`backend/tests/e2e`, `examples/broken-workloads/expected.yaml`) and CI jobs for
  it, for Postgres, for dependency audits and an image scan.
- Decision 2 applied: viewing and searching the activity log is core; `CLAUDE.md` corrected.

### Phase 1: One Coherent App

- One health vocabulary (`kubeiq/health`, `GET /api/v1/fleet/health`): the status bar, Overview,
  the Map and alerts count failing and degraded workloads the same way. "Connected" is no longer
  called "Healthy".
- Shared dialogs, confirmations, toasts, loading/empty/error states, focus ring and error pages;
  per-screen work on Overview, Cluster Doctor, the assistant, Map, Manager, Settings, Timeline
  and Pod Distribution (listed in `CHANGELOG.md`).
- The Playwright smoke test (`frontend/e2e/smoke.spec.ts`) and a CI job for it.
- Decision 3: the plan-limit message and Welcome link to the waitlist. No license-key check.

### Phase 2: What Makes It Worth Choosing

- **Detector Pack 2**: refused pods (quota, LimitRange, missing ServiceAccount, admission
  webhooks, Pod Security), storage, RBAC "forbidden", Ingress, autoscalers, evictions, DNS, Job
  deadlines, CronJobs, cert-manager certificates. Eight new examples; the gate covers 18.
- **Watch**: scheduled scans, incident history, alerts built from incidents with the root cause
  and fix, Overview shows since-when and what was resolved. Runs with no model by default.
- **Evidence**: every root cause lists the events, log lines and fields behind it.
- **Scorecard**: generated from the gate's report, shown on the website.
- A daily token budget for the model; investigations restart after a server restart.

### Phase 3: Land the Two Branches (not on the branch)

- **Cluster Security**: merged with its two code blockers fixed (proxy path filter with 22 bypass
  tests; report parsing off the event loop with a size cap) and 411 tests passing on SQLite and
  Postgres. Kept on the local branch **`release/0.4.0-security`** (`76b841e`), not on
  `release/0.4.0`, because the scanner downloads (8 pinned archives) and a live image scan could
  not run: GitHub release downloads came in at about 20 KB/s here.
- **KubeiQ Agent**: compiled and unit-tested for the first time (in a Go 1.24 container: vet
  clean, tests pass, binary builds). The end-to-end matrix was not run and the known protocol
  faults are not fixed. Per decision 4 it **moves to 0.4.1**. Its branch is untouched.

### Phase 4: Tell People

- Website: pricing per decision 1 (Watch, alerts and reports free; Pro and Enterprise not on
  sale, with a waitlist), the install page rewritten from the scripts, phone menu, keyboard
  Products menu, SEO basics, focus styles, `/security`, `/scorecard`, `/compare` (about KubeiQ
  only), corrected product pages.
- Docs: `docs/user/` (ten pages), `SECURITY.md`, README refresh, "Upgrading from 0.3.0" in the
  changelog, stale roadmap and architecture lines. The app's Docs links open the user guide.
- Version set to 0.4.0 in the backend and the app.

## Test Results

| Check | Result |
|-------|--------|
| Backend: format, lint, types | Pass |
| Backend tests, SQLite | 370 passed (37 gate tests skip without a cluster) |
| Backend tests, Postgres 15 (local) | 370 passed |
| Kind gate, no model (run 5, Kubernetes v1.37.0) | 37 passed: 18 of 18 root causes, 17 fixes recovered the workload, 1 runs only by design |
| Frontend: type check, lint, build | Pass |
| Playwright smoke test (local, kind) | Pass |
| Screenshot tour: 10 screens, light and dark, 1440px and 500px | Pass, no page or hydration errors; reviewed by eye |
| Website: lint, build; pages viewed at 1440px and 390px | Pass |
| Upgrade: real 0.3.0 SQLite backup to head | Pass, every row kept, integrity ok |
| Upgrade: Postgres database built at the 0.3.0 schema to head | Pass (Phase 0; synthetic rows, not a production dump) |
| Dependency audits (pip-audit, pnpm audit) | Clean (Phase 0) |
| Security branch: backend tests, SQLite and Postgres | 411 passed (on `release/0.4.0-security`) |
| Agent: `go vet`, `go test`, build | Pass (in a container; branch not merged) |

**Not run, so not claimed:**

- **GitHub Actions.** Nothing was pushed, so no CI job has run: the Postgres matrix, the gate,
  the smoke test, the audits and the Trivy image scan exist as workflow code only.
- **A real model.** No call was made to any provider. The `litellm` upgrade (1.106 to 1.114),
  the token budget and Watch's model opt-in are tested with fakes only.
- **The install.** `install.sh`, `docker compose` and the five-minute path were not run or timed.
- **Scanner downloads and a live image scan** (network, above).
- **The Agent matrix.**
- `make check` stops at the frontend step on this machine (`pnpm` is not on the PATH); the same
  commands were run through `corepack pnpm`.

## Left Out, and Why

| Item | Why |
|------|-----|
| Cluster Security on the release branch | Live checks impossible on this network; ready on `release/0.4.0-security` |
| KubeiQ Agent | Matrix not run, known faults open: 0.4.1 |
| Helm chart (stretch) | Its condition (cheap after the Agent's manifest work) does not hold |
| Demo Cluster (stretch) | Phase 1 did not end early; needs a recorded source |
| Scorecard model column | Needs a paid model run; the page says it is not measured |
| New screenshots and demo recording | The website still shows 0.3.0-era pictures |
| Named competitor comparison | Needs a human check of each tool's current docs |
| Analytics | Needs an outside service nobody has chosen |
| Cluster Map layout in a web worker | Could not be confirmed safe under Turbopack |
| Kind examples for LimitRange, Pod Security, evictions, DNS, CronJobs, failed mounts, autoscaler at maximum, certificates | Unit-tested only; hard or slow to reproduce on kind |
| Clean-up of old worktrees and merged branches | Decision 5: skipped, needs Ahmed's yes |

Known limits of what was built: only critical incidents alert; with Watch off there are no
workload alerts; a broken Ingress, autoscaler or volume claim on its own is in Cluster Doctor and
Watch but not in the workload health counts; certificate expiry is read from cert-manager only,
because Secret values are never read; raising a quota to exactly the pod count fixes the
incident but leaves no room for a rolling update.

## The "Very Good" Checklist

| # | Item | Verdict | Evidence |
|---|------|---------|----------|
| 1 | No known High finding | **Pass** | Must-fix 1 to 3 closed with tests that fail without the fix |
| 2 | Five minutes to a first diagnosis | **Not measured** | No install was run or timed, on any OS or cloud cluster |
| 3 | Every example right, with no model, in CI on kind | **Pass locally, CI not run** | 18 of 18 on kind here; the CI job has never executed |
| 4 | One verdict | **Pass** | One health source for status bar, Overview, Map and alerts; seen agreeing in the screenshot tour |
| 5 | No blank panes | **Mostly** | States, 500px and focus ring checked on ten screens; not every control on every screen was walked by keyboard |
| 6 | Survives a restart | **Pass in tests** | Scans requeue, alert state is stored; covered by unit tests, not by killing a real server mid-scan |
| 7 | Upgrades cleanly | **Partly** | Real 0.3.0 SQLite database migrates; Postgres tested with a synthetic 0.3.0 schema only; steps are in the changelog |
| 8 | The website shows what ships | **Partly** | Copy and pricing match the product; the screenshots are old |

Two of eight pass outright (1 and 4); 3 and 6 pass locally but not in the way the plan asks. The
release gate is not met.

## For Ahmed to Decide

1. **Waitlist destination.** The site links to a public GitHub issue form
   (`.github/ISSUE_TEMPLATE/waitlist.yml`, one constant `WAITLIST_URL`). It needs a `waitlist`
   label in the repository, and people may prefer a private form.
2. **Ship 0.4.0 without Cluster Security, or wait for it.** This also fixes migration numbers:
   without it, Security and the Agent must take numbers after `0014`, not `0011`/`0012`.
3. **`KUBEIQ_APP_URL`**: the docs now say to set it to the public address so alerts carry links.
4. The site pins `v0.4.0` in "Pin a Version" and links to `docs/user` and `SECURITY.md` on
   `main`: deploy the website only after the release is tagged.

## Next Session

1. Push the branch and let CI run; fix what the first real run finds.
2. On a good network, on `release/0.4.0-security`: run the eight downloads against their
   checksums, a live scan with images on kind, view the product in the app shell, then merge it
   into `release/0.4.0` (fast-forward) and add the website product page.
3. Run the install on a clean Linux and macOS machine and time it (checklist 2); run one
   investigation and one Watch scan with a real model.
4. Kill and restart a real server mid-scan and mid-alert (checklist 6); migrate a real Postgres
   0.3.0 dump if one exists (checklist 7).
5. New screenshots from this build (`frontend/e2e/tour.spec.ts` produces them) and the demo
   recording (checklist 8).
6. Agent for 0.4.1: fix close codes, half-close, protocol check and the image tag, then the kind
   matrix.
