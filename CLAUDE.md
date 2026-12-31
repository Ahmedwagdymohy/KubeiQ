# KubeiQ — Working Guide

This file is the entry point for any working session on this repo (human or AI).
Read it first, then check `docs/ROADMAP.md` for the current phase and next open task.

## What KubeiQ is

An open-core platform that brings AI to Kubernetes operations: AI investigations,
agents, MCP, and a self-hosted multi-cluster dashboard. The first product is
**Cluster Doctor**, the AI Kubernetes troubleshooting agent.

**Product model (ADR 0006):** KubeiQ is one platform installed with one command. Every product
(Cluster Doctor, future ones) is a module inside it, sharing clusters, LLM config, auth and
licensing. Never ship a product as a separate download. Paid tiers gate organization and scale
features (teams, SSO, RBAC, audit, more clusters), never core usefulness.

- **Core (OSS, Apache-2.0):** everything outside `ee/`.
- **Pro / Enterprise (commercial, `ee/`):** Pro: unlimited projects, 25 clusters, custom roles, SAML, LDAP and
  identity-provider groups. Enterprise: unlimited clusters, audit export, retention and the live audit stream,
  evidence packs, the record of AI tool calls. `auth/plans.py` is the one list (ADR 0080). Google and one
  OpenID Connect provider are core (ADR 0013, 0039). The activity log itself (viewing and
  search) is core: it is the safety record for ADR 0009. Scheduled scans, alerts and reports are
  core too.
  Enabled at runtime by a license key. Core must never import from `ee/`; `ee/` plugs into core
  through explicit extension points.

## Key decisions (see `docs/adr/`)

| ADR | Decision |
|-----|----------|
| 0001 | Open-core: Apache-2.0 core + commercial `ee/` |
| 0002 | Self-hosted data layer: Postgres (SQLite for local), own auth, SSE for realtime. No BaaS (InsForge dropped) |
| 0003 | Cluster access via official Kubernetes Python client behind a `ClusterSource` abstraction (kubeconfig now, in-cluster agent later). No `kubectl` subprocess |
| 0004 | LLM access via LiteLLM (provider-agnostic: OpenRouter, OpenAI, Anthropic, Bedrock, Azure, Ollama) |
| 0005 | Hybrid diagnosis: deterministic detectors first, then tool-calling LLM agent; async investigations streamed over SSE |
| 0007 | Cluster Map (`/map`): our own product reusing Headlamp's map logic (Apache-2.0, credited in `NOTICE`); health from our detectors |
| 0006 | One platform, one install; products are modules (own route, API, enable flag). Marketing site in `website/` is separate from the app |
| 0008 | Sign-in: master key admin (LiteLLM-style), users, sessions; projects scope clusters/namespaces (viewer/editor); limits now in 0038 |
| 0009 | Cluster changes are off by default; admin switch, editors only, confirmed in UI, every attempt audited |
| 0010 | Production: Caddy serves app + API on one origin (HTTPS with a domain), Postgres in Compose, images on GHCR |
| 0011 | Connecting clusters: `deploy/connect.sh` read-only service account (any cluster); GKE through the machine's Google identity, nothing stored |
| 0012 | Projects hold the clusters (lists show projects' clusters, admins too); first sign-in opens /welcome; limits now in 0038 |
| 0013 | Sign in with Google is free core (OIDC + PKCE on the server, invite only: admins allow emails with a role) |
| 0014 | One command connects a cluster: a one-time code, KubeiQ serves `connect.sh`, tests the cluster before saving, links local Docker networks (minikube) |
| 0015 | Usage history: a sample per cluster per minute in our own database, 10-minute averages after a day, 7 days; disk only from the kubelet, never guessed |
| 0016 | Cluster Security runs Trivy and Kubescape as pinned, checksum-verified subprocesses through a local read-only proxy (no writes, no Secrets, no exec); results merged and ranked; AI explains and drafts fixes |
| 0017 | KubeiQ Agent: in-cluster Go agent dials out over one WebSocket; byte streams multiplexed with flow control; a local gateway keeps `ApiClient` unchanged; the agent adds its own read-only token; one-time install codes, hashed revocable tokens |
| 0018 | Personal API tokens (read-only, act as their user, enforced in `auth/deps.py`) and a stateless MCP server at `/api/v1/mcp` on the official SDK |
| 0019 | What Changed: the cluster's own memory plus a journal of keyed fingerprints on Watch's schedule; "broke after" only when time, relation and earlier health support it |
| 0020 | License keys: Ed25519-signed, checked offline against public keys in the code only (no setting can change them); `ee/` registers through `core/extensions.py`; after expiry and 14 days of grace only adding more is refused |
| 0021 | Relations between objects are platform code (`relations/`), used by Cluster Map and by the impact check before a change |
| 0022 | Two-factor sign-in is core: TOTP + backup codes for password users, attempts counted in the DB, never for the master key or API tokens; admins can require it (setup-only sessions) |
| 0023 | Apply Fix: typed changes from the rules only (never a command or a model's), dry-run review bound to uid + resourceVersion, ADR 0009 gate, rules re-check the result, undo for 24 h |
| 0024 | Alert Intake: other tools' alerts start one bounded, focused investigation; a secret per source (not an API token), untrusted text, rules only by default, posting is opt-in |
| 0025 | Team Memory: signature from the rules, "fixed by" only with evidence, filtered by the reader's access in one place (memory/service.py), notes are untrusted text, rule candidates for admins |
| 0026 | Several AI connections; one place picks the model by kind of task (`settings/ai.py`), optional fallback that is always named; daily budget in tokens or money, reserved before each call; private AI endpoints allowed, metadata and redirects refused |
| 0027 | EKS and AKS through the machine's identity, like GKE: nothing stored, own SigV4 signer (no boto3), read access by EKS access entry or Azure roles; AKS needs Entra ID |
| 0029 | Public report links: off by default, a cleaned copy (not a view), hashed token in the URL fragment, always expires, stands on its creator's access; one public route |
| 0030 | Registry tag lookup: off by default, an evidence step before the rules, anonymous and public HTTPS only, connects to the checked address; a suggestion a person confirms |
| 0031 | Company sign-in (`ee/`): OIDC, SAML, LDAP; matched on the provider's lasting id, never email; group access stored apart from hand-set; tables in core |
| 0032 | Network coverage read from cluster state (`network/`, "not known" is an answer); uploads checked by Trivy confined by the kernel, no Checkov or Git source; registry logins only to their own host |
| 0033 | Activity export, retention and live stream (`ee/`): one masked shape for everything that leaves; retention pauses when the license ends and waits for the stream; at-least-once by event number, never in the request |
| 0034 | Helm releases from metadata only (Secret labels, object annotations), never the payload, also in ConfigMaps; the read-only role stays without Secrets; KubeiQ shows Helm commands and runs none; port-forward is a kubectl command, not a proxy |
| 0035 | Scheduled scans with the database as scheduler; "new" only against the same scanner version; an admin installs kube-bench and KubeiQ reads it; Falco through Alert Intake, never answered by a Doctor scan |
| 0036 | Access is decided by named permissions (`auth/access.py`); Viewer, Editor and Admin are fixed sets; custom roles are made in `ee/` and resolved in core; unknown names give nothing; when the license ends people keep their role |
| 0037 | `KUBEIQ_PRODUCTS` (env only) picks the products to run; `products/registry.py` says what each brings; off means its routes, MCP tools and loops do not exist; platform code asks `core/products.py`; the app learns it from `/auth/me` |
| 0028 | Helm chart: one pod, exactly one replica (Watch, alerts and intake are loops in the API process) |
| 0038 | Free plan: no user limit, 1 project, 5 clusters. Limits only stop adding, never remove |
| 0039 | One OpenID Connect provider is core: by invitation, verified email only. SAML, LDAP and groups are Pro |
| 0040 | Cluster text reaches a model fenced as data; model-written commands must pass the grammar in `agent/vetting.py` |
| 0042 | Metrics: one optional Prometheus-compatible source per cluster, read only through `metrics/` |
| 0044 | Upgrade Advisor: read-only, no model; never green when something could not be read |
| 0050, 0051, 0052 | GitOps read from the cluster's objects; fixes as pull requests, never merged; every rollout gets a verdict |
| 0054, 0055 | MCP: tools propose changes, a person approves; outside MCP servers over HTTP only, allowed tools only |
| 0060-0066 | Cluster Cost: amounts are estimates and say what they rest on; right-sizing is watched and put back; sleep schedules never on production |
| 0070 | Automatic fixes: off by default, five kinds, from rules only (never a model's), per project, checked and put back |
| 0080, 0081 | Pro is $30 a month per install; license keys issued by hand at first |
| 0085 | KubeiQ Cloud: one KubeiQ per customer (`KUBEIQ_HOSTED`, `deploy/cloud`), not multi-tenant |

The rest (0041, 0043 to 0090) are in [`docs/adr/README.md`](docs/adr/README.md).

Do not reverse an ADR silently — write a new ADR that supersedes it.

## Repository layout

```
backend/            FastAPI service (Python 3.12, uv). Package: backend/src/kubeiq
  src/kubeiq/
    api/            HTTP routes (versioned under /api/v1)
    core/           config, logging, shared utilities; extensions.py = the extension point ee/ registers into;
                    products.py = which products are on (is_on)
                    (plan, routes, sign-in, background tasks);
                    addresses.py = resolve and classify addresses the server calls
    clusters/       ClusterSource abstraction: kubeconfig, uploaded kubeconfigs, GKE, EKS and AKS (cloud identity;
                    shared base cloud.py, commands in cloud_commands.py), token, agent (tunnel);
                    meta.py = per-cluster settings (display name, labels, default namespace, thresholds);
                    kube.py = raw Kubernetes requests with path validation, shared by products
    connect/        one-command connect: one-time codes, served copy of deploy/connect.sh + rbac (make sync-connect)
    tunnel/         KubeiQ Agent (ADR 0017): tunnel protocol + mux, live agents and the local gateway (hub.py),
                    install codes/tokens (service.py), served install manifest (assets/)
    usage/          cluster summary for the status bar and dashboard (node readiness, metrics-server usage),
                    history.py = usage samples for trend lines (ADR 0015)
    collectors/     read-only evidence collectors (pods, events, logs, deployments, network)
    detectors/      deterministic rule engine (CrashLoopBackOff, ImagePull, OOM, ...)
    agent/          LLM agent: tools, prompts, structured output; chat.converse = the shared tool-calling chat loop,
                    scoped.py = assistant tools limited to the user's namespaces, log_analysis.py;
                    routing.py (get the client for a Task), llm.py (the only model call), budget.py, prices.py, usage.py
    fixes/          Apply Fix: plan (typed change to JSON patch), review, apply, undo, check with the detectors
    autofix/        automatic fixes: policy.py decides whether KubeiQ may act, engine.py acts (ADR 0070)
    rollouts/       a verdict for every rollout, after Watch's scans (ADR 0052)
    gitops/, git/   what Argo CD and Flux deliver; GitHub and GitLab connections (fixes/pulls.py opens the pull requests)
    metrics/, logsources/, mcp_sources/   evidence from outside the cluster, each optional
    fleet/, runbooks/, chatbot/   search across clusters; the team's own steps; Slack and Teams
    memory/         Team Memory: signature (pinned by tests), what ended an incident, recall filtered by access, rule candidates
    relations/      what depends on what between objects (ported from Headlamp), shared by the map and
                    Cluster Manager
    changes/        What Changed: cluster memory + change journal, correlation with incidents, undo commands
    intake/         Alert Intake: sources and their secrets, sender formats, matching alerts to workloads, engine;
                    triage.py = what a model makes of a runtime alert
    investigations/ orchestration, async jobs, progress events, reports to share (report.py facts,
                    report_text.py Slack and Markdown; cluster text is always escaped there)
    watch/          Watch: scheduled scans, incident history (watch_incidents); alerts are built from it
    security/       redaction of secrets/PII before anything reaches an LLM
    notifications/  channels (Slack, Teams, Discord, Telegram, webhook, email), rules, the alert engine;
                    outbox.py = messages that are said once
    network/        what limits each workload's traffic (NetworkPolicy, Calico, Istio); used by Cluster Security and
                    Cluster Map. core/manifest_checks.py = asking for a security check of YAML without importing Security
    sharing/        public links to a report: the cleaned copy, links, limits (api/v1/shares.py)
    registries/     tags of a public registry and the nearest one; core/public_https.py = every GET to a host
                    that a cluster or another server named
    settings/       Settings page backend: AI model + kubeconfig uploads, Fernet-encrypted, override env;
                    ai.py = AI connections and choices
    auth/           master key, users, sessions, projects/access checks (deps.py), plan limits, audit;
                    plan.py = limits and feature flags (plan.has_feature, plan.reached); two_factor.py;
                    changes.py = the gate every cluster change passes (switch, access, production name, audit)
    db/             persistence models, sessions, Alembic migrations (applied at startup)
    mcp/            MCP server: protocol (server.py) and read-only tools (tools.py) for other AI clients
    products/registry.py  every product: routes, MCP tools, background work; only this and main.py import products
    products/doctor/ Cluster Doctor's routes and MCP tools (its engine is investigations/, detectors/, agent/, fixes/)
    products/map/   Cluster Map: what the map reads, health, /api/v1/map
    products/manager/ Cluster Manager: kind discovery, Table API lists, YAML, events, logs, actions,
                    impact/ (what a change affects), namespace overview, helm/ (releases, from metadata),
                    forward.py (port-forward commands)
    products/cost/, products/upgrades/   Cluster Cost and Upgrade Advisor
    products/insights/ Timeline (events + KubeiQ activity) and Pod Distribution, /api/v1/insights (platform pages, always on)
    products/security/ Cluster Security (ADR 0016, 0032, 0035): scanner installs (tools.py), the read-only scan proxy,
                    manifest check (uploads.py, confine.py, manifests.py), registry logins (registry_access.py),
                    Trivy/Kubescape parsers, merge + risk ranking, AI summary and fixes, schedule.py, compare.py and
                    announce.py (what is new), nodes.py (kube-bench results), runtime.py (Falco), /api/v1/security
  tests/
frontend/           The self-hosted app: Next.js (TypeScript, Tailwind, App Router, React Query)
  src/app/page.tsx    Overview: cluster ledger (workload health per cluster), failing workloads, recent investigations
  src/app/doctor/     Cluster Doctor (/doctor?id=<investigation>; ?cluster=&namespace=&focus=<ref> starts a scan)
  src/app/map/        Cluster Map (React Flow + ELK); graph logic in src/lib/map (adapted from Headlamp)
  src/app/manager/    Cluster Manager (?cluster&namespace&kind&name&in are shareable)
  src/app/security/   Cluster Security (#findings, #vulnerabilities, #compliance are shareable; components/security)
  src/app/timeline/, src/app/distribution/  Insights: the event timeline and pod distribution
  src/app/login/      Sign-in page; AuthGate (components/auth) sends signed-out users here
  src/app/welcome/    First sign-in: create the project, then add clusters (AuthGate sends new admins)
  src/app/shared/     the page behind a public link: no app shell, no session
  src/app/settings/   Settings: AI model, clusters, cluster changes, users, projects, activity, account
  src/components/     UI building blocks (ui.tsx, icons.tsx), shell/ (sidebar, top bar, status bar,
                      command palette), overview/, doctor/ ...
  src/hooks/          use-investigation (SSE progress), use-me (signed-in user, access), use-can-edit, use-hash,
                      use-preferences (per-user settings saved on the server: pins, sidebar, last cluster)
  src/lib/api.ts      typed API client and SSE helper; lib/scope.ts = cluster in scope (status bar), lib/fleet.ts = workload health,
                      lib/navigation.ts = sidebar groups (also used by the palette and breadcrumb)
  src/lib/columns.ts  column choices per kind; overview-layout.ts = the user's arrangement of Overview (a new
                      card goes in CARDS in components/overview/overview.tsx)
website/            Marketing site (live at kubeiq.pages.dev): landing, product pages, pricing, install. Static export
agent/              KubeiQ Agent (Go, standard library only): tunnel client, mux, reverse proxy to the API server.
                    Dockerfile = multi-arch distroless image. `make check-agent` (skipped without Go)
cli/                `kubeiq` command line and kubectl plugin (Go, standard library only)
integrations/       Headlamp plugin (own npm project: `make check-headlamp-plugin`), MCP registry entry
ee/                 Commercial features (separate license): src/kubeiq_ee (license keys, sso/ company sign-in,
                    audit/ activity export, retention, live stream, roles.py custom roles), tools/license_tool.py;
                    its packages are the "ee" dependency group
                    (vendor signing tool), tests/
deploy/             install.sh (the one-line installer), uninstall.sh (removes only what it set up), connect.sh (read-only cluster access; edit here, then
                    `make sync-connect`), kube-bench.yaml (node checks; same), Caddyfile, rbac/,
                    helm/ (the chart), cloud/ (one KubeiQ per customer), verify/ (recorded runs)
examples/           Intentionally broken workloads; expected.yaml is the gate (root cause + working fix, no model);
                    scoreboard/ is the public open set, never added to the gate's numbers
docs/               Architecture, roadmap, ADRs, agent.md (the KubeiQ Agent: how it works, install, troubleshooting),
                    requirements/ (planned product work, one file per area)
```

## Commands

```bash
# Backend
cd backend && uv sync                 # install
uv run uvicorn kubeiq.main:app --reload
uv run pytest                         # tests (SQLite)
KUBEIQ_TEST_DATABASE_URL=postgresql+asyncpg://user:pass@localhost:5432/scratch uv run pytest   # same suite on Postgres (the database is emptied)
uv run pytest --part 1/3               # one of three parts of the suite; CI runs them side by side
KUBEIQ_E2E_KUBECONFIG=/tmp/kubeiq-e2e.kubeconfig uv run pytest tests/e2e -v   # the release gate, on a kind cluster only
uv run ruff check . && uv run ruff format --check .
uv run mypy src

# Frontend
cd frontend && pnpm install
pnpm dev                              # http://localhost:3000
pnpm lint && pnpm build

# Website (marketing)
cd website && pnpm install && pnpm dev   # http://localhost:3001
pnpm lint && pnpm build                 # static export to website/out
# Pushes to main that touch website/ deploy it to Cloudflare Pages (.github/workflows/website.yml)

# Full stack
docker compose up --build             # proxy, app, API and Postgres; everything on :3000
make check                            # everything CI runs; run before every commit
make check-ee                         # commercial code in ee/, with the backend's environment

# KubeiQ Agent (Go; CI runs these, make check skips them without Go)
cd agent && gofmt -l . && go vet ./... && go test ./...
docker build --build-arg VERSION=dev -t kubeiq-agent:dev agent   # then KUBEIQ_AGENT_IMAGE=kubeiq-agent:dev
make fmt                              # auto-format backend
make sync-connect                     # after editing deploy/connect.sh, rbac or kube-bench.yaml (KubeiQ serves copies)
make sync-chart sync-cli              # after editing deploy/Caddyfile or deploy/rbac (the chart and the CLI hold copies)
make check-chart                      # the Helm chart; needs helm, not part of make check
cd backend && uv run python -m kubeiq.auth.plans --write ../docs/plans.md   # after editing auth/plans.py
cd backend && uv run alembic revision --autogenerate -m "..."   # new DB migration

# Local test cluster
kind create cluster --name kubeiq-dev # adds context kind-kubeiq-dev

# Sign in locally: user "admin", password = master key (never print or commit it)
#   backend/.kubeiq-master-key  (generated on first start when KUBEIQ_MASTER_KEY is unset)
# API calls: curl -H "Authorization: Bearer $(cat backend/.kubeiq-master-key)" ...
```

## Engineering rules

- **Read-only by default.** Cluster changes exist only in Cluster Manager and in Cluster Doctor's
  Apply Fix (`detectors/changes.py` lists what a rule may offer), always through `auth/changes.py`:
  behind the admin switch, for admins and project editors, with a UI confirmation and an audit record
  (ADR 0009). Never read Secret values: fetch Secrets as `PartialObjectMetadata`. Helm's release
  records (`sh.helm.release.v1.*`) count as Secrets in ConfigMaps too: ask `clusters.kube.hides_values`
  before reading a ConfigMap by name.
- **Every API route checks access.** Routers are mounted behind `current_principal`; per-request
  scope checks use `auth.deps.check(user, <permission>, cluster_id, namespace)`, with a permission from
  `auth/access.py`; anything cluster-wide is checked with namespace `None`. New endpoints
  that touch a cluster must call it. Tests authenticate with the master key from `tests/conftest.py`.
  A session that must set up two-factor first reaches only routes marked `@before_two_factor`.
- **API tokens only read.** A personal token may call GET routes only. A POST that only reads the
  cluster needs `@reads` (`auth/deps.py`) to be open to them; list it in `tests/test_api_tokens.py`.
- **Memories go through `memory/service.py`.** It filters them by the reader's access. Rewording a
  detector's cause must keep its signature (`tests/test_memory_signature.py`).
- **Redact before LLM.** All logs/evidence pass through `security/` redaction before being sent
  to any model.
- **Model-written commands** are shown only through `agent/vetting.keep`. A model never decides what runs.
- **Outside addresses.** A feature that calls an address an admin typed checks it with `core/addresses.py` and
  `hosted.check_public`; one that uses the machine's own identity is closed with `hosted.self_hosted_only`.
- **Git.** Pull requests go through `fixes.pulls.open_change_pull_request`. Never merge, force-push or delete.
- **Never green by default.** When something could not be read, say so. A feature not yet tried on the real
  service carries the Preview pill (`components/ui.tsx`).
- **One way to a model.** New AI features add a `Task` in `agent/connection.py` and call
  `agent.routing.get_llm`; never call LiteLLM directly.
- **Public routes are listed.** A field added to a report stays off public links until it is named in
  `sharing/models.py`; a route without sign-in must be added to the list in `tests/test_sharing.py`.
- **Multi-tenant ready.** Every persisted entity carries `org_id`, even in single-tenant mode.
- **Structured everything.** Pydantic models at every boundary; LLM output is schema-validated.
- **Bounded evidence.** Collectors cap log lines/bytes; never dump an entire cluster into a prompt.
- **Config via env** (`KUBEIQ_*`, see `backend/.env.example`). No secrets in code or git.
  Values saved in Settings override env. Secrets saved there are encrypted (`settings/crypto.py`)
  and are write-only: APIs return `*_set` / last-4 hints, never the value.
- **UI follows `docs/design.md`**: logo-cyan accent, dark + light themes, Manrope for all text
  (mono only for commands/resource refs), concise root causes, no internals shown to users.
  Use the Tailwind tokens (`bg-surface`, `text-muted`, `bg-accent`, ...), never hard-coded colors.
- **Events are history.** Kubernetes keeps events for an hour. A detector that reads events must
  also check the present state, or it reports a problem that is already fixed. A new detector gets
  an example in `examples/broken-workloads` and a line in `expected.yaml` when kind can reproduce it.
- **Fix commands must be complete.** Users copy them as-is. Build them with `detectors/commands.py`:
  fill values from evidence, named placeholders only for unknowable values, verify on the workload.
- Products live in the app sidebar (the shell in `components/shell/app-shell.tsx`, mounted by
  `providers.tsx`): Cluster Doctor (`/doctor`), Cluster Map (`/map`), Cluster Manager (`/manager`),
  Cluster Security (`/security`), Cluster Cost (`/cost`), Upgrade Advisor (`/upgrades`).
  A new product = a new module using only shared platform code: an id in `core/products.py`, an entry in
  `products/registry.py` and one in `frontend/src/lib/products.ts`. Link to a product's page with
  `ProductLink` (or check `useProducts`), never a bare `Link`. `tests/test_products.py` fails when
  products import each other or the platform imports one. Add it to the website too (product page).
- Code adapted from Headlamp (Apache-2.0) keeps its copyright header plus a "Modified by the KubeiQ
  Authors" note saying what changed. Reference clone: `~/Desktop/headlamp-reference`.
- Website vs app: marketing copy, pricing and install instructions belong in `website/`; the app
  never shows marketing. Every "Get Started" points to the single install page. `website/` shares the
  brand tokens (accent, ink, status colours) with `frontend/src/app/globals.css`; change both together.
  The grounds differ by design: the app is "Sheet", the website "Helm" (see `docs/design.md`).
- Frontend uses Next.js 16 — read `frontend/AGENTS.md` and the bundled docs before using new APIs.
- Verify UI changes visually: headless Chrome screenshots (`--headless=new --screenshot`, add
  `--force-dark-mode` for dark). Minimum width is 500px, so test phone layouts in a 390px iframe.
  After renaming/moving files, restart `next dev` with a clean `.next` (stale cache causes
  false hydration errors).
- Keep `.gitignore` patterns narrow. A broad glob (`kubeconfig*`) once hid `kubeconfig.py` from git
  *and* from ruff. For risky changes, verify on a fresh clone: `git clone . /tmp/k && make -C /tmp/k check-backend`.
- **The gate.** Every workload in `examples/broken-workloads` must get the right root cause and
  a working fix with no AI model (`backend/tests/e2e`, expectations in `expected.yaml`). A new
  detector adds its broken example and its expectation in the same change.
- A kubeconfig from outside (upload, connect) never reaches the Kubernetes client with `exec`,
  `auth-provider` or file references: `settings/kubeconfigs.py` refuses and strips them.
- Keep code simple and modular; match surrounding style; add tests with every feature.

## Git workflow

Branches (full guide in `CONTRIBUTING.md`):

| Branch | Purpose | Branches from | Merges into |
|--------|---------|---------------|-------------|
| `main` | Released code only. Every commit is a release or a hotfix; tags `vX.Y.Z` live here | — | — |
| `staging` | Integration: finished features collect and get tested together before a release | `main` | `main` (release) |
| `feat/<name>` | One feature | `staging` | `staging` |
| `fix/<name>` | One bug fix | `staging` | `staging` |
| `hotfix/<name>` | Urgent fix for a released version | `main` | `main`, then `main` into `staging` |
| `docs/`, `chore/`, `refactor/`, `ci/` | Non-feature work | `staging` | `staging` |

- Never commit directly to `main` or `staging`; work on a branch, in a git worktree
  (e.g. `/tmp/kq-<name>`) so the main checkout stays untouched.
- A branch merges into `staging` only after it is tested and approved (`make check` green).
  Merge with `--no-ff` so each feature stays one visible unit; delete the branch afterwards.
- A release merges `staging` into `main` (`--no-ff`), bumps the version, updates `CHANGELOG.md`
  and tags `vX.Y.Z`. Features land under `## Unreleased` in `CHANGELOG.md` as they reach `staging`.
- Keep feature branches current by merging `staging` into them, not by rebasing shared branches.
- Conventional commits: `feat:`, `fix:`, `docs:`, `chore:`, `refactor:`, `test:`, `ci:` with
  optional scope, e.g. `feat(backend): add pod collector`.
- Short, professional messages. **No AI/Claude attribution or co-author lines** in commits or PRs.
- Commit in logical units and push after each completed unit.

## Definition of done (per feature)

1. `make check` passes (same checks as CI). Never commit unformatted code.
2. `docs/ROADMAP.md` checkbox ticked; new decisions captured as an ADR.
3. This file updated if layout, commands, or rules changed.
4. Committed and pushed on its branch, then merged into `staging` once approved.
