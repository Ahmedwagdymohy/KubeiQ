# Next Release Plan (0.4.0)

Written 2026-12-21 from a read-only scan. Nothing in the repository was changed except this file.
It is a proposal: nothing here is scheduled until it moves into `docs/ROADMAP.md`.

## The Short Version

1. **The next release is mostly built already.** `main` is 0.3.0. `staging` is 18 commits and
   about 13,000 lines ahead (the whole `docs/requirements` 01 to 08 backlog), and two finished
   features sit on unmerged branches: Cluster Security and the KubeiQ Agent. A plan written from
   `main` alone would propose things that exist. This plan is written from `staging`.
2. **Three security holes must close before anything ships.** All three were reproduced locally:
   an uploaded kubeconfig can run a command on the KubeiQ server, a `..` in a Cluster Manager
   request escapes the namespace a user is limited to, and redaction lets `DB_PASS=...` and
   `sk_live_...` through to the model. Details in [Must Fix](#must-fix-before-release).
3. **The app says three different things about the same cluster.** On the demo cluster the status
   bar says "Healthy", Overview says "9 failing of 25 workloads", and the Map says "26 problems".
   One health vocabulary is the single most visible UX fix.
4. **The website describes a product two releases old.** None of the 0.4.0 features appear on it,
   the screenshots show the old shell, and the pricing page sells alerts (already free in core) and
   PDF reports (a usefulness feature) as Pro, which breaks the product model.
5. **What would make people pick KubeiQ** is not another dashboard screen. It is three things no
   competitor combines in one self-hosted install: continuous diagnosis that arrives with the fix
   (Watch), proof for every root cause (Evidence), and a safe gateway other AI tools can use (MCP).
6. **Recommended 0.4.0**: ship what is on staging, hardened and coherent, plus Security, the Agent
   as beta, Watch, Evidence, a second detector pack and a kind end-to-end gate. MCP, What Changed
   and Apply Fix lead 0.5.0.

Sizes used below: **S** up to a day, **M** two to four days, **L** one to two weeks, at this
project's recent pace.

## How This Was Checked

| What | How |
|------|-----|
| Backend, frontend, website, docs | Four parallel code reviews of a plain export of `staging` |
| Unmerged branches | A separate review of exports of `feat/cluster-security` and `feat/kubeiq-agent` against `staging` |
| The app | `staging` run from a scratch copy against the local kind cluster (`kubeiq-demo` workloads), fresh database, no AI model; screenshots of sign-in, welcome, Overview, Doctor (with a rule-based scan), Map, Manager, Timeline, Pod Distribution, Settings, in light, dark and at 500px |
| Top security claims | Reproduced by hand (see each item) |

Limits: no AI model was configured, so the Assistant, log analysis and AI investigations were
reviewed in code only. Nothing was tested on Postgres, on a cloud cluster or behind Caddy. The Go
agent was never compiled. File references are `path:line` on `staging` unless a branch is named.

## Where the Code Is

| Branch | State | What it holds |
|--------|-------|---------------|
| `main` | 0.3.0, released 2026-10-30 | Doctor, Map, Manager phases A and B, one-command connect |
| `staging` | 18 commits ahead, CI green, not released | Grouped sidebar, status bar, command palette, Clusters screen, cluster cards with recorded usage, live resource tables, YAML edit with diff, terminal, files, log viewer, AI log analysis, Assistant, Timeline, Pod Distribution, notifications with alert rules, grouped Settings |
| `fix/assistant-first-message` | 1 commit ahead of staging | First message of a new Assistant chat was not sent |
| `fix/sidebar-resources` | 2 commits ahead of staging | Kind search stays above the list |
| `feat/cluster-security` | 4 commits ahead, partly live-tested | Trivy and Kubescape scans behind a read-only proxy, `/security`, ADR 0016 |
| `feat/kubeiq-agent` | 7 commits ahead, never run end to end | Go agent that dials out, `AgentSource`, Settings panel, ADR 0017 |

Housekeeping that the release needs and that waits for an OK: both feature branches add Alembic
revision `0011` (merge Security first as `0011`, renumber the Agent to `0012` with
`down_revision = "0011"`); 20 stale worktrees under `/tmp/kq-*` are marked prunable; merged
branches were never deleted; the app still reports version 0.3.0 on staging.

## Scan Findings

### Solid

- **The diagnosis pipeline.** Detect, correlate, then rules or AI. Root causes are ranked above
  symptoms (`backend/src/kubeiq/detectors/correlate.py:15`), a fallback guarantees no unhealthy
  pod is dropped (`detectors/fallback.py:12`), and one crashing detector cannot break a run
  (`detectors/registry.py:29`).
- **Fix commands filled from evidence.** A running image of the same repository, a doubled memory
  limit, a patch to the real probe port (`detectors/commands.py`, `detectors/probes.py:81`). In
  the test scan every one of the 9 issues came back with a root cause, a command and a check
  command with no model configured. This is the product's strongest asset.
- **Secrets are never read by value.** Manager uses `PartialObjectMetadata`
  (`products/manager/resources.py:82-104`), apply refuses Secrets (`products/manager/edit.py:63`),
  the read-only role omits them.
- **Access checks are consistent.** Every route that touches a cluster checks scope, with one real
  hole (incident chat, below). Core never imports `ee/`; backend products never import each other.
- **The change path** (ADR 0009): admin switch, editor check, typed name on production clusters,
  dry run before apply, eviction-based drain.
- **Frontend discipline.** Tokens are used almost everywhere, investigations and Manager objects
  have shareable URLs, lists follow watches and virtualise, preferences are saved per user, the
  copy voice is coherent. The phone layout of Overview is good.
- **Install and uninstall.** Idempotent, generated secrets, `--keep-data`, `--dry-run`.

### Thin or Unfinished

| Area | What is there | What is missing |
|------|---------------|-----------------|
| Agent loop | 6 steps, 3 AI incidents per run, one repair prompt (`agent/agent.py:28-106`) | No token or cost tracking, no budget, no context management, no eval set, no defence against instructions hidden in logs |
| Redaction | One 62-line regex file, applied per collector | No single chokepoint before the model; event messages and container termination messages are not redacted (`collectors/events.py:67`, `collectors/pods.py:112-123`) |
| Investigations | In-process tasks (`investigations/runner.py:39`) | A restart marks every running scan failed; no retry |
| Alerts | A real 60s loop, 7 rules, 6 channels | State is a module global (`notifications/engine.py:41`): a restart re-sends and loses resolutions; no alert history; the loop does not run detectors, so alerts carry no root cause |
| Scans | On demand only | No schedule |
| Metrics | Node CPU and memory from metrics-server | No pod metrics, no Prometheus; detectors and the agent never see usage. The Assistant suggests "Is anything close to running out of CPU or memory?" and has no tool to answer it (`api/v1/ai.py:389`) |
| Licensing | Limits 3 users, 1 project, 3 clusters are constants (`auth/plan.py`) | No license check exists and `ee/` holds only a README. A team of four cannot use KubeiQ today even by paying |
| MCP | Promised in `CLAUDE.md` | No server. No personal API tokens either; the master key is the only API credential |
| Rate limits | 5 failed sign-ins per username per 5 minutes, in memory | Not per IP, so anyone can lock out `admin`; AI routes are unmetered, so any viewer can spend the model budget |
| Sessions | HttpOnly, SameSite=Lax, 7 days | No session list, no revoke; changing a password keeps other sessions alive (`api/v1/auth.py:184-195`) |
| Terminal | Session open is audited | No idle timeout, access is not re-checked after the socket opens |
| Scale out | Single process | SSE broker, alert state, sign-in throttle and caches are in memory; two replicas would fail each other's scans |
| Tests | 196 backend tests, strong on detectors, commands, connect | No frontend tests at all, no end-to-end test, nothing on Postgres, no live model test |
| Error handling in the app | Per-query messages | No `error.tsx`, `not-found.tsx` or error boundary: one render error blanks the app |

### Missing

- **Detectors** for PVC Pending and failed mounts, ResourceQuota and LimitRange rejections, Job
  backoff limit and CronJob misses, HPA at max or without metrics, Ingress and TLS (expiring
  certificates), evictions, admission webhook failures, RBAC Forbidden, CoreDNS health, CPU
  throttling, NetworkPolicy isolation. Jobs, CronJobs, HPAs, PVCs and Ingresses are already
  collected for the Map and never reach a detector.
- **Change awareness**: no rollout history diff, no Helm, no Argo CD or Flux awareness.
- **Intake**: no Alertmanager or PagerDuty webhook.
- **Distribution**: no Helm chart, no EKS or AKS identity, no user documentation (Docs links to
  the README), no `SECURITY.md`, no release automation.

### Must Fix Before Release

Ordered by severity. "Reproduced" means it was run locally during this scan.

| # | Severity | Problem | Evidence | Fix |
|---|----------|---------|----------|-----|
| 1 | High | **A kubeconfig can run a command on the KubeiQ server.** The upload only warns about `users[].user.exec` and says KubeiQ "cannot run" it (`settings/kubeconfigs.py:30`), then `clusters/uploaded.py:70` loads it with the Kubernetes client, which does run it. Reachable by an admin upload and by `POST /api/v1/connect` with a valid one-time code | Reproduced: the same call with `exec.command: touch` created the file | Reject `exec` and `auth-provider` users at upload and at connect, strip them before loading, add tests |
| 2 | High | **`..` escapes the namespace in Cluster Manager.** `products/manager/kube.py:20-21` accepts `..` as a resource or name and the HTTP client collapses it | Reproduced read-only: `list` with `resource=".."`, `namespace=kubeiq-demo` returned every namespace. The same path builder serves `delete`, so a namespace editor could delete a namespace (not executed) | Reject `.` and `..` segments, check the kind against discovery, add tests for bare `..` |
| 3 | High | **Incident chat ignores namespace limits.** It builds unscoped tools (`api/v1/investigations.py:137`), so a viewer limited to one namespace can ask it to read logs or a ConfigMap in another | Read in code; needs a model to exercise | Use the scoped tools the Assistant already has (`agent/scoped.py`); same for investigations (`agent/service.py:53`) |
| 4 | Medium | **Redaction misses common names.** `DB_PASS=`, `ENCRYPTION_KEY=`, `AccountKey=`, `sk_live_...` pass; multi-word values are masked to the first space | Reproduced with `redact()` | Widen the key list, add entropy and known-prefix checks, one redaction chokepoint in the LLM client, redact event and termination messages |
| 5 | Medium | **One malformed model reply fails the whole scan.** `"confidence": null` raises an uncaught `TypeError` (`agent/agent.py:37`) | Read in code | Validate with the schema, fall back to the rule result for that incident |
| 6 | Medium | **False "Resolved" alerts** when a cluster becomes unreachable (`notifications/engine.py:192-260`) | Read in code | Treat unreachable as unknown, not resolved; persist alert state |
| 7 | Medium | **Denied changes are not audited** (`products/manager/api.py:271, 386`, `terminal.py:69`), against ADR 0009's "every attempt" | Read in code | Audit before raising |
| 8 | Medium | **Sign-in fails for emails over 64 characters on Postgres**: `audit_events.username` is 64 wide, users are 254 (`db/models.py:307`) | Read in code; SQLite hides it | Widen in a migration; run CI on Postgres |
| 9 | Medium | **Files tab never works on production-labelled clusters** (`products/manager/api.py:327, 346` pass no confirmation) | Read in code | Ask for the name once per session |
| 10 | Medium | **Next.js 16.4.2 has a published security advisory** (app and website). The dev server stops on first start to say so and recommends `next upgrade` | Seen at startup | Upgrade both, re-run lint and build |
| 11 | Low | Webhook channels accept internal addresses and follow redirects (`notifications/channels.py:22`); the plan-limit alert fires forever on a free install (`engine.py:219`); four tables lack `org_id` (`db/models.py:74, 215, 260, 286`) | Read in code | Small fixes, one commit each |

Before merging the two branches (full lists are in the review notes; the release blockers are):

- **Cluster Security** (about 3 to 4 days): the scan proxy filters Secrets with a regex on the raw
  path (`products/security/proxy.py:36`), which encoded or dotted paths can get around; the pinned
  scanner downloads and their 8 checksums were never exercised; image scanning was never run
  live; large reports are parsed on the event loop with no size cap.
- **KubeiQ Agent** (about 5 to 7 days): never compiled, never run against the Python side; a
  graceful KubeiQ restart closes tunnels with the "revoked" code, so every agent may sleep 5
  minutes (`tunnel/hub.py:98-100`); the install manifest pins an image tag that only exists after
  a release tag; no protocol version check; no Helm chart.

## New Ideas, Ranked

The field as of mid-2026, from general knowledge (verify before quoting on the website): k8sgpt has
broad analyzers and an operator; kubectl-ai is a terminal assistant; HolmesGPT (Robusta) investigates
alerts from Prometheus with many toolsets; Komodor's strength is change tracking; Headlamp and Lens
are browsers with AI added on. None is a self-hosted install that diagnoses with no model, hands over
a complete command, shows the map, and manages the cluster. KubeiQ's edges to build on: **works with
no model**, **complete fix and check commands**, **read-only and redacted by design**, **one
install**.

Every idea below is core unless marked. Paid tiers stay on organisation and scale.

| # | Idea | Size | Release |
|---|------|------|---------|
| 1 | Watch: continuous diagnosis | L | 0.4.0 |
| 2 | Evidence: proof under every root cause | S to M | 0.4.0 |
| 3 | Detector Pack 2 | M | 0.4.0 |
| 4 | Scorecard: a public accuracy benchmark from the e2e suite | M | 0.4.0 |
| 5 | Demo Cluster: value in 60 seconds with no cluster | M | 0.4.0 (stretch) |
| 6 | MCP server and personal API tokens | M | 0.5.0 |
| 7 | What Changed | L | 0.5.0 |
| 8 | Apply Fix: the reviewed, verified fix | M | 0.5.0 |
| 9 | Blast Radius before a change | M | 0.5.0 |
| 10 | Alert intake (Alertmanager, PagerDuty) | M | 0.5.0 |
| 11 | Team Memory: "last time this was fixed by" | M | 0.5.0 |
| 12 | Incident report and share | S to M | 0.5.0 |
| 13 | Model budget and routing | S to M | 0.5.0 |
| 14 | `kubectl iq` plugin | S | after 6 |
| 15 | Rightsizing | M | later |
| 16 | Cluster Replay | L | later |
| 17 | Upgrade Advisor | M | later |

### 1. Watch: Continuous Diagnosis

- **What**: KubeiQ scans each cluster on a schedule and keeps **incidents** with a life: new,
  ongoing, resolved, came back. The alert that reaches Slack is not "pod crashlooping" but the
  root cause, the fix command and a link, from the same engine as Cluster Doctor. Overview gains
  an Incidents list ("payment: DATABASE_URL missing, since 09:14, third time this week").
- **Who**: on-call engineers and small platform teams without an observability stack.
- **Why**: today KubeiQ only answers when asked. Every competitor's alert says what broke; ours
  would say why and how to fix it, and the rule engine makes it free to run all day with no model.
- **Depends on**: persisted alert state (fixes must-fix 6), investigations that survive a restart,
  a signature per incident for dedup. Reuses the alert loop, channels and detectors that exist.
- **Tier**: core. The pricing page lists "Scheduled scans and alerts" as Pro; see
  [Decisions Needed](#decisions-needed).

### 2. Evidence: Proof Under Every Root Cause

- **What**: each root cause gets a "Show Evidence" fold with the exact items that led to it: the
  log line, the event, the field in the spec, each linking to the object in Manager at that line.
  For AI results, "Looked at" lists what was read. A result with thin evidence says so.
- **Who**: anyone who has been burned by a confident wrong answer from an AI tool.
- **Why**: trust is the reason people do not act on AI diagnoses. The detectors already hold the
  evidence; it is just not shown. Small work, large effect on credibility.
- **Depends on**: detectors returning evidence references (most do), Manager deep links with a tab
  in the URL (UX fix 9).

### 3. Detector Pack 2

- **What**: PVC Pending and failed mounts, quota and LimitRange rejections, Job backoff limit and
  CronJob misses, HPA at max or without metrics, Ingress without backend and expiring TLS
  certificates, evictions, admission webhook failures, RBAC Forbidden, CoreDNS health. Each with
  filled fix and check commands and a broken example in `examples/`.
- **Who**: everyone; these are the failures after the first ten.
- **Why**: "works with no model" is only as strong as the rule coverage. This roughly doubles it
  and most of the data is already collected for the Map.
- **Depends on**: moving the Map's extra collectors into shared `collectors/`.

### 4. Scorecard

- **What**: the kind end-to-end test (open in the roadmap) applies every example, runs a scan and
  compares against a golden root cause. The same run, with a model, scores the AI path on harder
  cases (`crashloop-unknown-error`). Publish the table on the website: scenario, found with rules,
  found with model X, time.
- **Who**: evaluators comparing tools; us, as the release gate.
- **Why**: nobody in this space publishes accuracy. It turns testing work into the strongest
  marketing claim available, and it catches regressions in prompts and detectors.
- **Depends on**: kind in CI; a model key as a CI secret for the AI column (optional, nightly).

### 5. Demo Cluster

- **What**: "Try with a sample cluster" on the Welcome page and on the website. It loads a
  recorded evidence bundle of the broken examples through a `ClusterSource`, so every screen
  works with no cluster, no kubeconfig and no model.
- **Who**: first-time visitors, people evaluating at work without cluster access.
- **Why**: today the first value needs an install, a project, a connected cluster and a scan. The
  recorded source also gives the website a live demo and gives tests a fixture.
- **Depends on**: a recorded `ClusterSource`; a read-only flag so nothing pretends to change it.

### 6. MCP Server and Personal API Tokens

- **What**: KubeiQ exposes its tools over MCP: investigate, list incidents, get a diagnosis, read
  logs, search objects, analyse logs. Each caller uses a personal token that carries their project
  scope. Read-only, redacted, audited.
- **Who**: engineers using Claude Code, Cursor or kubectl-ai who want cluster answers in their
  editor without handing it a kubeconfig.
- **Why**: it turns KubeiQ from one more AI tool into the safe gateway for all of them: scoped,
  redacted and logged in one place. `CLAUDE.md` already promises MCP. Personal tokens are needed
  anyway; the master key is the only API credential today.
- **Depends on**: API tokens (hashed, scoped, revocable), the scoped tool set from must-fix 3.

### 7. What Changed

- **What**: for each incident, the changes just before it started: the image, env or resources
  diff between ReplicaSet revisions, a ConfigMap edit, a node that went away, a scale event, and
  who made it when it came through KubeiQ. "Broke 4 minutes after the image went from 1.4.2 to
  1.5.0", with the rollback command.
- **Who**: on-call engineers; most incidents follow a change.
- **Why**: this is Komodor's whole pitch and nothing open source and self-hosted does it well. The
  watches already run for live tables.
- **Depends on**: a change journal fed by the watches (metadata and spec diffs, never Secret
  values), retention settings. Helm and GitOps awareness can come later.

### 8. Apply Fix

- **What**: "Review Fix" on a diagnosis opens the change as the same dry-run diff the YAML editor
  uses, applies it under ADR 0009's rules, then runs the check commands and a focused re-scan and
  reports "Fixed" or "Still failing" with a one-click undo.
- **Who**: editors on clusters where changes are on.
- **Why**: it closes the loop from finding to fixed inside one tool, safely. Copying a command to
  a terminal stays the default for read-only installs.
- **Depends on**: fixes expressed as patches as well as commands (`detectors/commands.py`), the
  existing diff and audit path.

### 9. Blast Radius

- **What**: before delete, drain, scale to zero or a restart, the confirmation shows what depends
  on the object from the Map's relations: the Services and Ingress routes that point here, the
  disruption budget that blocks it, the pods that will move.
- **Who**: anyone about to change production.
- **Why**: the Map graph exists and no browser uses it at the moment of risk.
- **Depends on**: a shared relations module (Manager cannot import the Map product).

### 10. Alert Intake

- **What**: a webhook that takes Alertmanager, PagerDuty or Opsgenie alerts, runs a focused
  investigation on the workload named in the alert and replies in the Slack thread with the root
  cause.
- **Who**: teams that already have alerts and too many of them.
- **Why**: meets teams where they are; this is HolmesGPT's lane and KubeiQ's answers are more
  actionable.
- **Depends on**: Watch (1) and API tokens (6).

### 11. Team Memory

- **What**: when an incident resolves, KubeiQ keeps its signature and what fixed it. The next time
  the same signature appears the diagnosis opens with "Seen 3 times. Last fixed on 12 November by
  raising the memory limit to 512Mi". Frequent AI conclusions become candidates for new rules.
- **Who**: teams; the person on call who was not there last time.
- **Why**: the roadmap's learning loop, made visible to users. It compounds: the longer KubeiQ
  runs, the better it gets, which a stateless CLI cannot match.
- **Depends on**: Watch (1) for incident lifecycle.

### 12. Incident Report and Share

- **What**: "Copy for Slack", a Markdown post-mortem, and a print stylesheet that gives a clean
  PDF from the browser. A read-only share page for people without an account is a later step.
- **Who**: whoever has to tell the team what happened.
- **Why**: small, and a diagnosis that cannot leave the app is half used. The pricing page lists
  PDF reports as Pro; see [Decisions Needed](#decisions-needed).

### 13. Model Budget and Routing

- **What**: tokens and cost per investigation and per day, a daily cap, a cheaper model for
  summaries and log analysis, the strong model for investigations.
- **Who**: admins who pay the model bill.
- **Why**: any viewer can spend the budget today and nothing shows what was spent.

### Later

- **`kubectl iq why deploy/payment`**: a thin plugin over the API, once tokens exist.
- **Rightsizing**: requests against measured usage with patch commands; needs pod metrics.
- **Cluster Replay**: scrub the Map across the last day using the change journal and usage history.
- **Upgrade Advisor**: deprecated APIs and version skew before a Kubernetes upgrade.

## UI/UX Review: The App

Judged against `docs/design.md`. The design system is followed well; the problems are coherence,
missing states and accessibility, not style. Paths are under `frontend/src/`.

### Across Every Screen

| # | Problem | Fix | Size |
|---|---------|-----|------|
| 1 | **Three verdicts for one cluster.** The status bar says "Healthy" (meaning reachable and nodes Ready) beside "16 of 20 pods running"; Overview says "9 failing of 25 workloads"; the Map says "26 problems" (it counts every object) | One vocabulary. The status bar shows connection ("Connected") and workload health ("9 failing", red, opens Doctor). The Map counts workloads like Overview and shows objects as a secondary figure | M |
| 2 | **Dialogs.** Six `role="dialog"` implementations, none traps or restores focus or locks scroll (`components/modal.tsx:22`, `shell/app-shell.tsx:98`, `shell/command-palette.tsx:265`, `manager/object-actions.tsx:200`, `doctor/incident-chat.tsx:72`, `assistant/assistant-panel.tsx:94`) | One `Dialog` primitive used everywhere | M |
| 3 | **Eight destructive actions use `window.confirm`** (`settings/clusters-section.tsx:68, 75, 163`, `users-section.tsx:134, 147`, `projects-section.tsx:134`, `notifications-section.tsx:90`, `gke-connect.tsx:65`), against the design's question-titled dialogs | One `ConfirmDialog` on the primitive above | M |
| 4 | **No focus style.** 25 `outline-none`, inputs change a 1px border colour, no global `:focus-visible` | One rule in `app/globals.css`, remove the overrides | S |
| 5 | **No error boundary, `not-found` or `error.tsx`.** A render error blanks the app. A hydration error was logged on `/map` during the run | Add both pages and a boundary per product; fix the Map hydration mismatch | S |
| 6 | **Blank or "Loading" panes** in Doctor (shared-link wait), Map, Manager, Timeline and Pod Distribution when there is no cluster or data is loading | Shared `Skeleton` and `EmptyState` with a next action | M |
| 7 | **Details disappear on narrow screens.** Timeline details are `hidden lg:flex` (`insights/timeline.tsx:218`), Activity details `hidden xl:flex` (`settings/activity-section.tsx:167`), ledger actions hide below `lg` (`overview/overview.tsx:514`) | Open details as an overlay sheet below the breakpoint | M |
| 8 | **Raw cluster ids** such as `upload:x/ctx` in Doctor history, Overview and Activity (`doctor/history-list.tsx:73`, `overview/overview.tsx:667`, `settings/activity-section.tsx:159`) | One `clusterName(id)` lookup | S |
| 9 | **No toasts.** Success messages are inline spans that never clear; Copy gives no feedback | One toast, used for copy, save and apply | S |
| 10 | **Duplicated building blocks**: three namespace pickers, two segmented controls, two tab bars, two relative-time helpers, button classes copied as strings | Move to `components/ui.tsx`; times get an absolute tooltip | M |
| 11 | **Polling.** 16 `refetchInterval` sites; the same summary sits under two query keys; Overview downloads the full Map for every cluster every 30s to count workloads (`overview/use-fleet.ts:44-55`) | A small fleet-health endpoint, one key per resource | M |
| 12 | **The shortcut hint always says "Ctrl K"**, also on a Mac; Ctrl+1 to 9 collides with browser tabs on Windows and Linux | Show ⌘ on macOS; use Alt+1 to 9 or make it a setting | S |

### Screen by Screen

**Sign-In and Welcome**
- Sign-in is clean. A backend error shows a raw message with no retry
  (`components/auth/auth-gate.tsx:50`).
- Welcome has no sign-out or theme toggle, renders nothing while loading and falls through to
  Create Project if the projects query fails (`onboarding/welcome.tsx:24-33`). The done step is a
  text "✓" (`welcome.tsx:47`); use the icon.
- The project step asks for a name before the user has seen anything. Prefill "My Project", make
  it one click, and put the Demo Cluster choice here (idea 5).

**Overview**
- When the clusters query fails the headline stays "Checking your clusters" and the ledger says
  "No clusters yet"; with no reachable cluster, Failing Workloads says "Nothing is failing"
  (`overview/overview.tsx:40-42, 356, 587-590`). Show the error with Retry; say nothing is
  failing only when something was checked.
- The empty state tells everyone, including viewers, to "Add a kubeconfig in Settings", which is
  not the recommended method (`overview.tsx:357-362`). Say "Connect a Cluster", for admins only.
- "Failing Workloads" also lists degraded ones, and listed `checkout` as a failing Deployment
  while its pod runs (the problem is its Service). Name the section "Needs Attention" and show
  the kind that is actually broken.
- The metrics-server fix lives in a tooltip (`overview/cluster-cards.tsx:300`). Put it in a
  terminal block.
- With Watch (idea 1) this page becomes the incident inbox: what is broken now, since when, what
  came back.

**Cluster Doctor**
- The page keeps its own cluster list, a third switcher beside the status bar and the palette
  (`doctor/cluster-panel.tsx:59-69`). Remove it; keep namespace and Investigate. The empty right
  side is then a wide blank; use it for suggested scopes ("kubeiq-demo: 9 failing").
- The result header has no cluster, namespace, time or Re-run (`doctor/doctor.tsx:300-307`), and
  the namespace select beside it still says "All namespaces" for a scan of one namespace.
- Affected Resources are plain text (`doctor/incident-list.tsx:172-176`). Link each to Manager
  and Map.
- Severity is a colour-only dot (`components/ui.tsx:14-22`). Add a label for screen readers and a
  shape or word for colour-blind users.
- History is five rows with no filter, loading or error state (`doctor/history-list.tsx:52`).
- On a phone the results sit below the cluster list and history, so Investigate looks like it did
  nothing (`doctor/doctor.tsx:147-160`). Scroll to results.
- Chat: no Stop while answering, a failed thread leaves an empty card
  (`doctor/incident-chat.tsx:277, 333, 350`).

**Assistant**
- Closing the panel unmounts it and loses the conversation in view and any answer in flight
  (`assistant/assistant-panel.tsx:57`). The design promises the opposite. Keep it mounted.
- Rename and Delete appear only on hover, so touch and keyboard cannot reach them; Delete has no
  confirmation (`assistant-panel.tsx:149, 198-203`).
- No Stop, no streaming of the answer text, answers cannot contain links to objects.
- Merge `fix/assistant-first-message`.

**Cluster Map**
- Every status change rebuilds the canvas and resets zoom and pan, on a 10s poll
  (`map/map-canvas.tsx:71`, `map/cluster-map.tsx:103`). Keep the instance, update nodes in place,
  fit only when the scope changes. This is the most irritating bug in daily use.
- "Live" labels a poll. Use the watch feed or say "Updated 10s ago".
- Selection, search and Problems Only are not in the URL, so Manager's "Show on Map" lands on the
  namespace, not the object (`map/cluster-map.tsx:44-47`).
- The details panel has no "Open in Cluster Manager" or Logs.
- Layout runs on the main thread (`lib/map/layout.ts:22-29`); move it to a worker before large
  clusters.
- The badge uses `text-white` (`map/kube-node.tsx:43`): a token violation.

**Cluster Manager**
- Rows are not reachable by keyboard (`manager/resource-table.tsx:236`).
- CPU and Memory columns show a column of dashes when metrics-server is missing. Hide them and
  say once why, as the design says for usage elsewhere.
- Opening an object hides the table below `xl` and the panel is a fixed 640px
  (`manager/cluster-manager.tsx:201, 218`). Make it resizable like Doctor's sidebar.
- The open tab is not in the URL (`manager/object-panel.tsx:34`), so a logs view cannot be shared.
- A YAML draft is lost on a tab switch with no warning (`object-panel.tsx:124`).
- Changing the terminal font size reconnects and kills the shell (`manager/pod-terminal.tsx:100`).
- Logs refetch the full tail every 3s and render 2,000 rows unvirtualised
  (`manager/pod-logs.tsx:64, 195`). Stream and append.
- A link to a kind the cluster does not serve ends on one grey line and a breadcrumb with an
  empty segment. Offer the kind list.
- Merge `fix/sidebar-resources`.

**Timeline**
- It is a raw event list: "BackOff ×18872" for each pod with pod UIDs in the text. Group repeats
  per workload, strip UIDs, add a thin activity strip over the last hours so it reads as a
  timeline, and put filters in the URL (`insights/timeline.tsx:60-62`).

**Pod Distribution**
- On a one-node cluster it shows "100 Well Balanced", which means nothing. Say "One node; balance
  applies from two".
- It says "1 pod pending" in Issues and "2 pending" on the node card (different definitions:
  unscheduled against phase Pending). Use "not scheduled" and "starting".
- Pod squares are colour-only and not links (`insights/pod-distribution.tsx:135`).

**Settings**
- AI Model copy exposes internals: "rules only", `KUBEIQ_LLM_MODEL`
  (`settings/ai-section.tsx:19, 56, 104, 187`). Say "without a model".
- Activity shows raw action ids, searches on every keystroke and refetches every 10s
  (`settings/activity-section.tsx:77, 91-94`).
- Below `lg` the 14 areas become one long horizontal strip with no groups
  (`settings/settings-view.tsx:51`). Use a select or a sheet with the groups.
- Panels are small islands on a wide empty sheet. Cap the content width and centre it.
- The sidebar's Activity row never shows as active (`shell/sidebar.tsx:291`).

**Shell**
- Breadcrumb parts are not links, and one was missing a React key
  (`shell/app-shell.tsx:216-235`).
- The palette reports "Nothing matches" when the search failed
  (`shell/command-palette.tsx:292-295`).
- The status bar disappears when the summary fails (`shell/status-bar.tsx:76`).
- Pin buttons are hover-only (`shell/sidebar.tsx:394`).

## UI/UX Review: The Website

Paths are under `website/src/`. The "Helm" art direction is distinctive and should stay. The
content is the problem.

| # | Where | Problem | Fix | Size |
|---|-------|---------|-----|------|
| 1 | Every page | Screenshots and copy show the 0.2-era app. Nothing from 0.4.0 appears: Assistant, log analysis, Timeline, Pod Distribution, cluster cards, command palette, alerts, terminal, YAML diff | Re-shoot every screen from the release build; add a "What Else Is Aboard" section on the home page | L |
| 2 | `components/plans.tsx:13-27` | Pro sells "Scheduled scans and alerts" (alerts are free in core) and "PDF investigation reports" (usefulness, not scale). No prices, no waitlist; the only action is "Watch the repository" | Paid tiers list only users, projects, clusters, custom roles, SSO, audit export and retention. Add a comparison table, an FAQ and a waitlist address | M |
| 3 | `app/install/page.tsx:73-146` | Says the installer "builds it" (it pulls images), names `KUBEIQ_FRONTEND_PORT` (it is `KUBEIQ_PORT`), claims the manual path is "exactly" what the installer does (it skips the generated secrets, so Postgres gets the default password), sends people to Cluster Doctor (first sign-in opens Welcome), and omits connecting a cluster, HTTPS, pinning a version, backup and upgrade | Rewrite from `deploy/install.sh` and the README; pin a release tag in the command | M |
| 4 | Header (`components/site-header.tsx:17-23`) | No navigation on phones at all; the Products menu is hover-only with no `aria-expanded` or Escape | A menu sheet; a real disclosure button | S |
| 5 | Home, new `/compare` | No positioning against any other tool | A "Why KubeiQ" band on the four edges, and a plain comparison page (checked against each tool's current docs before publishing) | M |
| 6 | New `/security` | The trust story is three rows on the Doctor page | One page: read-only role, Secrets as metadata, what is redacted, what reaches the model, audit, how to report a vulnerability. Add `SECURITY.md` | M |
| 7 | "Docs" everywhere (`lib/site.ts:6`, app sidebar) | Links to the README. There is no user documentation | A docs section: install, connect clusters, AI model, alerts, Google sign-in, cluster changes, backup and upgrade, troubleshooting | L |
| 8 | `app/layout.tsx:19-23` | No Open Graph image, `metadataBase`, sitemap, robots, structured data or 404. Shared links have no preview | Add them; move to the real domain when it is ready (`docs/ROADMAP.md:59`) | S |
| 9 | Home hero (`app/page.tsx:14-27`) | No motion proof and one action. The line does not say self-hosted, read-only or "works without a model" | A 30 to 45 second loop of scan to fix; a second action "See a Real Scan"; one line with the three facts | M |
| 10 | Product pages | Doctor repeats the home page. Manager says "Logs Without a Terminal" while the app now has a terminal. Map says it "refreshes every few seconds". No page for the Assistant, Insights, Security or the Agent | Rewrite Manager and Map; add pages as each product ships (CLAUDE.md rule) | M |
| 11 | Tokens and focus | `hover:bg-black`, `shadow-2xl shadow-black/30`, `text-white`, seven hex values in `components/kube-mascot.tsx:17-23`; no `:focus-visible` style, no skip link; `.press` and the bearing finder fade have no reduced-motion fallback | Tokens, one focus rule, the two fallbacks | S |
| 12 | Performance | `images.unoptimized` ships full JPEGs; both theme images render and the dark one is preloaded for light users (`components/blocks.tsx:22-27`); the chart is 559 KB | Pre-size to AVIF and WebP at build; load one theme's image | S |
| 13 | Small facts | "9 failing workloads" while `examples/` holds 10; "Node pressure" against the README's `NotReady`; "ready under the Products menu" (now a sidebar) | Fix with the reshoot | S |
| 14 | Measurement | No analytics, so installs and copies of the command are invisible | Privacy-friendly analytics with a copy-install event | S |

Docs outside the site: the README omits everything on staging and its roadmap excerpt is stale;
`CHANGELOG.md` has no "Upgrading from 0.3.0" section although users must re-run the connect
command; `docs/architecture.md` and three roadmap lines (`ROADMAP.md:51, 57, 59`) are out of date;
backup instructions leave out the `kubeiq-data` volume that holds the generated keys.

## The Release Plan

### What "Very Good" Means

0.4.0 ships when all of these are true, each one checked, not assumed:

1. **No known High finding.** Must-fix 1 to 3 are closed with tests that fail without the fix.
2. **Five minutes to a first diagnosis.** A fresh machine, the one-line install, Welcome, one
   connect command, one scan. Timed on Linux and macOS, with kind and with one cloud cluster.
3. **Ten of ten.** Every workload in `examples/` gets the right root cause and a working command
   with no model, in CI on kind. The new detectors add their own examples to the same gate.
4. **One verdict.** Status bar, Overview and Map agree on the same cluster.
5. **No blank panes.** Every screen has a loading, empty and error state with a next action, works
   at 500px, and every control is reachable by keyboard with a visible focus ring.
6. **Survives a restart.** A running scan resumes or retries; alerts do not re-send or falsely
   resolve.
7. **Upgrades cleanly.** A copy of a real 0.3.0 database (SQLite and Postgres) migrates and the
   upgrade steps are written in the changelog.
8. **The website shows what ships.** Every claim has a screen behind it, and pricing matches the
   product model.

### Phase 0: Stabilise Staging (about 1 week)

Nothing new. Make what exists safe to release.

1. Must-fix 1 to 11, each on its own `fix/` branch with a test.
2. Merge `fix/assistant-first-message` and `fix/sidebar-resources`.
3. Upgrade Next.js in the app and the website.
4. CI: run backend tests on Postgres as well as SQLite; add dependency and image scanning.
5. The kind end-to-end job with `examples/` (the open Phase 4 roadmap item). This becomes the gate
   for every later phase.
6. Test the upgrade from a copy of a 0.3.0 database.

### Phase 1: One Coherent App (about 1.5 weeks)

1. One health vocabulary (cross-cutting 1).
2. The `Dialog`, `ConfirmDialog`, `Skeleton`, `EmptyState` and toast primitives, the global focus
   rule, `error.tsx` and `not-found.tsx` (cross-cutting 2 to 6, 9).
3. The Map keeps its view; selection in the URL; "Open in Cluster Manager".
4. Manager: keyboard rows, tab in the URL, YAML draft guard, terminal font size, streamed logs,
   hidden usage columns without metrics.
5. Doctor: drop the duplicate cluster list, result header with Re-run, linked resources, phone
   order.
6. Assistant stays mounted; Stop; reachable actions.
7. Overview: honest empty and error states, the fleet-health endpoint.
8. Narrow-screen details as sheets; cluster names instead of ids; Timeline grouping; the Pod
   Distribution wording.
9. A Playwright smoke test of the main flow: sign in, welcome, scan, open an issue, open an object.

### Phase 2: What Makes It Worth Choosing (about 2.5 weeks)

1. **Detector Pack 2** (idea 3), with examples, inside the Phase 0 gate.
2. **Evidence** (idea 2).
3. **Watch** (idea 1): scheduled scans, incident lifecycle, root cause in the alert, the Incidents
   list on Overview. This also delivers the roadmap's "AI summaries in alerts".
4. **Scorecard** (idea 4): publish the table from the gate.
5. **Model budget**, the minimum from idea 13: tokens per investigation recorded and a daily cap,
   because Watch makes unattended model use possible.

### Phase 3: Land the Two Branches (about 2 weeks, can overlap Phase 2)

1. **Cluster Security**: fix the proxy path filter and add bypass tests, run the scanner download
   on all four platforms, run a live image scan, move parsing off the event loop, then merge as
   migration `0011`.
2. **KubeiQ Agent**: compile and test the Go code, build the image, run the end-to-end matrix on
   kind with the API server unreachable from KubeiQ (requests, log follow, watch, exec, revoke,
   restart of each side, behind Caddy), fix the close codes and the half-close, add the protocol
   check, renumber the migration to `0012`, merge. **Ships labelled Beta** unless the whole matrix
   passes.
3. Both need a good-network session, as noted when they were built.

### Phase 4: Tell People (about 1.5 weeks)

1. Reshoot every screenshot and record the demo loop from the release build.
2. Fix pricing and the install page; add the mobile menu, focus styles, SEO basics.
3. New pages: Security product, the Agent on the install page, `/security` (trust), `/compare`,
   the Scorecard.
4. A first docs section (install, connect, AI model, alerts, changes, backup and upgrade,
   troubleshooting); point every "Docs" link at it.
5. README refresh, `SECURITY.md`, "Upgrading from 0.3.0" in the changelog, the stale roadmap and
   architecture lines.
6. Release: merge `staging` into `main`, bump to 0.4.0, tag.

Total: about 7 to 8 weeks of work end to end, less with Phases 2 and 3 in parallel.

### The Cut Line

| In 0.4.0 | Why |
|----------|-----|
| Everything on staging, hardened | It is built; the risk is in not finishing it |
| Must-fix 1 to 11 | A security tool cannot ship a server-side command hole |
| The coherence pass (Phase 1) | It is what "professional" feels like |
| Detector Pack 2, Evidence, Watch, Scorecard | The reasons to pick KubeiQ |
| Cluster Security | Built and mostly tested |
| KubeiQ Agent, as Beta | Unblocks private clusters, the most painful field problem so far |
| Website, pricing and docs refresh | Nobody finds out otherwise |

| Stretch for 0.4.0 | Condition |
|-------------------|-----------|
| Demo Cluster (idea 5) | Only if Phase 1 ends on time; it needs the recorded source |
| Helm chart | Only if the Agent's manifest work makes it cheap |

| Waits for 0.5.0 | Why it waits |
|-----------------|--------------|
| MCP server, API tokens, `kubectl iq` | High value, but new surface that needs its own security review |
| What Changed | Needs the change journal; best built once Watch has incident start times |
| Apply Fix, Blast Radius | Write paths; safer after a release of the read path settling |
| Alert intake, Team Memory, incident reports | Build on Watch |
| License key check in `ee/`, lifting limits | See the decision below |
| EKS and AKS identity, port-forward, Helm releases, two-factor sign-in, several AI providers | Already on the roadmap; none is the reason someone picks KubeiQ |

| Later | |
|-------|-|
| Rightsizing, Cluster Replay, Upgrade Advisor, multi-replica operation, custom roles, generic SSO | |

### Decisions Needed

1. **Pricing against the product model.** The website sells scheduled scans, alerts and PDF
   reports as Pro. Alerts are already in core, and all three are usefulness, not scale.
   *Recommendation*: Watch, alerts and reports are core. Pro is more users, projects and clusters
   plus custom roles; Enterprise is SSO, audit export and retention, per-team AI keys, managed
   hosting.
2. **Audit.** `CLAUDE.md` lists audit logs as paid; the full searchable log is in core today.
   *Recommendation*: keep viewing and search in core (it is a safety feature for ADR 0009), keep
   export, retention and the live stream for `ee/`, and correct `CLAUDE.md`.
3. **The free limits have no way up.** Three users, one project, three clusters are constants
   with no license check, so a fourth teammate is simply refused. *Recommendation*: for 0.4.0
   make the limit message offer a waitlist address so demand is captured; build the signed
   offline license key in `ee/` in 0.5.0.
4. **The Agent in 0.4.0.** *Recommendation*: yes, as Beta, if the kind matrix passes; otherwise it
   moves to 0.4.1 rather than holding the release.
5. **Clean-up that needs a yes**: prune the 20 dead worktrees and delete merged branches.

### Risks

- **Scope.** 0.4.0 already carries more new surface than 0.1 to 0.3 together. Phases 0 and 1 are
  the release; if time runs short, cut from Phase 2 (Scorecard first, then Watch's Incidents list),
  never from Phase 0.
- **Unrun code.** The Agent's Go code and the scanner downloads have never executed. Budget for
  surprises, hence Beta.
- **Model-dependent paths are the least tested.** No test in the suite talks to a real model. The
  Scorecard's nightly run with a model is the mitigation.
- **Watch can spend money unattended.** It must default to rules only, with the model opt-in and
  capped.
