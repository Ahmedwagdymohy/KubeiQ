# Roadmap

Status legend: `[x]` done · `[ ]` open · `[~]` in progress.
Update this file in the same commit that completes a task.

## Phase 1 — Foundation
- [x] Repository governance: license, README, CLAUDE.md, ADRs, roadmap
- [x] Design system (`docs/design.md`)
- [x] UI revamp: "Sheet" app (framed shell, cluster ledger Overview) and "Helm" website (chart room, bearing finder)
- [x] "Console" look of the app: top bar, menu by task, command bars, Essentials, resource pages with tabs (ADR 0091)
- [x] Backend skeleton: FastAPI, config, structured logging, `/healthz` `/readyz`, tests
- [x] Frontend skeleton: Next.js + Tailwind landing/dashboard shell with backend status
- [x] Docker images + `docker-compose.yml`
- [x] CI: backend lint/type/test, frontend lint/build

## Phase 2 — Cluster access & evidence
- [x] `ClusterSource` abstraction + kubeconfig implementation (list contexts, per-context client)
- [x] `GET /api/v1/clusters` — list clusters from kubeconfig with reachability/version
- [x] Collectors (read-only, bounded): pods, events, logs, workloads, services/endpoints, nodes
- [x] `POST /api/v1/evidence` — raw evidence bundle for debugging
- [x] Redaction module for secrets/tokens in logs and env
- [x] Read-only RBAC manifest (`deploy/rbac/kubeiq-readonly.yaml`)

## Phase 3 — Diagnosis engine
- [x] Deterministic detectors: CrashLoopBackOff, ImagePullBackOff, OOMKilled, Pending/FailedScheduling, probe failures, rollout stuck, selector mismatch / no endpoints
- [x] Catch-all for unexplained unhealthy pods; config-error and init-container detectors
- [x] LiteLLM client (timeouts, retries, any provider incl. LiteLLM proxy)
- [x] Tool-calling agent with read-only tools; structured `Diagnosis` output (verified live via LiteLLM proxy)
- [x] Agent tool: read ConfigMap contents (redacted; `configmaps` added to RBAC)
- [x] Agent tools: Job/CronJob support in `describe_workload`
- [x] Run AI investigations for multiple incidents in parallel
- [x] Evidence-based confidence scoring
- [x] `POST /api/v1/diagnose` — synchronous end-to-end diagnosis
- [x] Complete fix commands: values filled from the cluster, named placeholders only for unknowable values, separate workload-level "check that it worked" commands
- [x] Detector Pack 2: pending volume claims and failed mounts, ResourceQuota and LimitRange rejections, missing ServiceAccount, admission webhook failures and denials, Pod Security violations, RBAC Forbidden in app logs, Job deadline, CronJobs not starting, HPA (missing target, no metrics, at max), Ingress to a missing Service, cert-manager certificate expiry, evictions, CoreDNS down
- [x] Evidence under every root cause: the log line, event or field, linked to the object; AI results list what the model looked at
- [x] One health verdict (`health/`): failing and degraded workloads counted the same way in the status bar, Overview, Cluster Map and alerts

## Phase 4 — Product experience
- [x] Persistence (SQLAlchemy + Alembic; Postgres / SQLite) with `org_id`, migrations on startup
- [x] Read-only cluster connection for any provider: `deploy/connect.sh` creates a ServiceAccount and prints its kubeconfig (ADR 0011)
- [x] One command connects a cluster: one-time code, tested before saving, local Docker networks linked, GKE Check Access (ADR 0014)
- [x] GKE through the machine's Google identity: projects in Settings, clusters discovered, short-lived tokens, nothing stored
- [x] EKS through the instance role (EKS access entry with the view policy), ADR 0027; not yet tried on a real account
- [x] AKS through the managed identity (Azure RBAC reader), ADR 0027; not yet tried on a real account
- [x] Async investigations: `POST /api/v1/investigations`, SSE progress stream with replay, history API
- [x] `GET /api/v1/clusters/{id}/namespaces`
- [x] Cluster Doctor UI: cluster picker, live progress, incident list, history, shareable links
- [x] Light/dark themes, logo, Products menu
- [x] Settings page: AI provider, model, endpoint and key; kubeconfig uploads; limits (secrets encrypted at rest)
- [x] Sign-in: master key admin (generated at install), users, sessions, sign-in throttling (ADR 0008)
- [x] Projects: access to clusters and namespaces with viewer and editor roles, enforced on every API route
- [x] Activity log of sign-ins, access and settings changes
- [x] Projects hold the clusters; first sign-in sets up a project and its clusters; (ADR 0012). Free plan: no user limit, 1 project, 5 clusters (ADR 0038)
- [x] Broken-workload scenarios in `examples/` (18) + kind-based e2e test: the release gate (`backend/tests/e2e`, `examples/broken-workloads/expected.yaml`)
- [x] Watch (`watch/`): scheduled scans with rules only, incidents with a life (open, resolved, came back), an opt-in model within the daily budget; Overview shows since when and Resolved Recently
- [x] Alerts from Watch's incidents: the failing-workload alert carries the root cause, the fix command and since when; alert state survives restarts
- [x] Hardening for 0.4.0: uploaded kubeconfigs cannot run programs, wider redaction applied again at the single model call, chat and scans scoped to readable namespaces, webhooks kept off internal addresses, refused changes audited
- [x] User guide (`docs/user/`) and `SECURITY.md`

## Phase 4.5 — Platform shape (ADR 0006)
- [x] Decision: one platform, one install, products as modules; website separate from the app
- [x] `website/`: landing page (moved from the app), Cluster Doctor product page, pricing, install page
- [x] One-line installer `deploy/install.sh` (`curl -fsSL .../install.sh | sh`), verified end to end
- [x] App Home at `/`: product tiles and recent investigations
- [x] Product modules in the backend (`products/doctor/`) with enable flags (`KUBEIQ_PRODUCTS`, ADR 0037)
- [x] Deploy the website (static export): Cloudflare Pages at kubeiq.pages.dev (`.github/workflows/website.yml`)

## Phase 4.6 — Cluster Map (ADR 0007)
- [x] Decision: own product built on Headlamp's map logic, health from our detectors
- [x] Backend `products/map`: resources + relations + health, `GET /api/v1/map`
- [x] `/map` UI: React Flow + ELK layout, grouping, collapsed groups, kind icons, details panel
- [x] Investigate: unhealthy node opens Cluster Doctor scoped to it, incident expanded
- [x] Live refresh, problems-only filter, search
- [x] Website product page for Cluster Map
- [x] Group by node and by app label (`app.kubernetes.io/instance`), like Headlamp
- [x] More kinds: NetworkPolicies, Gateway API routes, StatefulSet volume claims
- [x] All-namespaces overview that stays fast on large clusters (Headlamp's graph simplification)

## Phase 4.7 — Cluster Manager (ADR 0009)
- [x] Phase A, read-only: kind discovery grouped into categories (custom resources included), lists via the Table API, YAML, events, live pod logs
- [x] Secrets as metadata only; values never fetched
- [x] Investigate and Show on map from any object
- [x] Logs on Deployments, StatefulSets, DaemonSets, ReplicaSets, Jobs and Services: pick one of their pods, problems first
- [x] Phase B, opt-in changes: admin switch, scale, restart, delete, cordon/uncordon, editors only, confirmations, activity log
- [x] Website product page and pricing
- [x] Phase C: exec into containers, edit YAML with a diff, files, drain, trigger and suspend jobs (behind the switch, audited)
- [x] Helm releases (read-only, metadata only) and port-forward commands (ADR 0034)
- [x] Node view with usage (metrics-server)
- [x] Namespace overview page
- [x] Watch-based live updates instead of polling
- [x] Blast Radius: what a change affects, shown in its confirmation (ADR 0021)

## Phase 5 — Production & distribution
- [x] Helm chart (ADR 0028); the OCI publish workflow has not run yet
- [ ] KubeiQ Agent: in-cluster agent that connects out over WebSocket, for private and firewalled clusters (ADR 0017, [docs/agent.md](agent.md))
  - [x] Tunnel protocol and `AgentSource` (`ClusterSource`): concurrent and streamed requests, exec, reconnects
  - [ ] Agent image (GHCR, multi-arch), install manifest served by KubeiQ, Helm chart. Done: Go agent, Dockerfile, publish job, served manifest. Open: a Helm chart of its own
  - [x] Settings › Clusters › Agent: install command with a one-time code, live status, revoke
  - [x] End-to-end test on kind with a KubeiQ that has no access to the API server (`backend/tests/e2e/test_agent.py`)
- [x] Production Compose stack: one-origin proxy with automatic HTTPS, Postgres, generated secrets, readiness on the database
- [x] Versioned multi-arch images to GHCR (`main`, `x.y.z`, `latest`); the installer pulls them
- [x] Changelog (CHANGELOG.md) and tagged releases

## Product requirements (planned)
Full requirements in [docs/requirements](requirements/README.md); items move here when scheduled.
- [x] App shell: grouped sidebar, pinning, cluster status bar, Ctrl+1..9, a command palette that finds resources (01)
- [x] Clusters screen: one row per cluster, labels and environments, add/edit dialog with tabs, thresholds (02). The Agent method connects through the KubeiQ Agent (ADR 0017)
- [x] Settings regrouped; General, Appearance, License, About, danger zone; user status (03)
- [x] Two-factor sign-in: TOTP and backup codes, admin reset and an optional rule for everyone with a password (03, ADR 0022)
- [x] Several AI providers with a default (03)
- [x] Multi-cluster dashboard cards with real usage history (04), moved and resized by the user
- [x] Resource tables with status and usage columns, live watches, YAML edit with diff, log viewer, terminal (05). Columns can be resized; bottom drawers stay a side panel
- [x] Pod Distribution and Timeline; health-first map with pod dots on closed cards (06)
- [x] AI log analysis and a cluster assistant (07)
- [x] A filterable audit log, notifications to Slack, Teams, Discord, Telegram, email and webhooks, viewer limits tested (08)
- [x] Several AI providers, model routing with optional fallback, usage and cost, daily budget in tokens or money (ADR 0026)
- [x] AI summaries in alerts (opt-in)
- [x] Team Memory: remember what fixed an incident and show it the next time (ADR 0025)
- [x] Alert Intake: Alertmanager, PagerDuty and Opsgenie webhooks start focused investigations (ADR 0024)
- [ ] Alert Intake: check a real delivery from Alertmanager, PagerDuty and Opsgenie
- [x] Apply Fix: reviewed, checked and reversible fixes from Cluster Doctor (ADR 0023)
- [x] What Changed: changes before each incident, with who made them and the undo command (ADR 0019)
- [x] Personal API tokens and a read-only MCP server (ADR 0018)
- [x] Permissions as verbs and custom roles (`ee/`, ADR 0036)
- [x] Cluster Security phase 1: Trivy and Kubescape through a read-only proxy, merged and ranked findings, image CVEs, NSA/MITRE/CIS compliance, AI summary and fixes (09, ADR 0016)
- [x] Cluster Security phase 2: network coverage, Gatekeeper violations, manifest check, private registries (ADR 0032)
- [ ] Pin and install KubeLinter automatically (checksums, parser checked against a real report)
- [ ] Try network coverage on real clusters with Calico, Cilium, Istio and Gatekeeper
- [x] Cluster Security phase 3: scheduled scans, what is new since the last scan, node checks from kube-bench, runtime alerts from Falco (09, ADR 0035)

## 2027 plan
Built together on one branch at the end of 2026, waiting for release. Open parts are listed below each theme.

**Prove and distribute**
- [x] Verified environments page built from recorded runs (ADR 0043)
- [x] Public scoreboard, rules-only column (ADR 0041)
- [x] Command line, kubectl plugin and local mode (ADR 0045)
- [x] Metrics as evidence (ADR 0042)
- [x] Agent context and untrusted text (ADR 0040)
- [x] Slack and Teams bot (ADR 0047)
- [x] Alert grouping and five more senders (ADR 0046)
- [x] Upgrade Advisor (ADR 0044)
- [x] Plans in one list, one free OpenID Connect provider, selling guide (ADR 0038, 0039, 0080, 0081)
- [x] Website buying path: pricing, compare pages, Cloud waitlist, contact, changelog (ADR 0090)
- [ ] Record runs on GKE, EKS and AKS
- [ ] Model columns of the scoreboard
- [ ] Publish the Homebrew tap, the krew entry and the Slack app
- [ ] Approving a fix from chat

**Connect**
- [x] GitOps awareness, Git connections, fixes as pull requests, deployment verification (ADR 0050 to 0052)
- [x] Fleet search, inventory and compare (ADR 0053)
- [x] MCP server v2 and MCP sources (ADR 0054, 0055)
- [x] Log sources (ADR 0056)
- [x] Accepted risks, add-on views, runbooks, detector packs, Headlamp plugin (ADR 0057 to 0059)
- [ ] Try each with the real service: GitHub, GitLab, Argo CD, Flux, Loki, Elasticsearch, OpenSearch

**Save**
- [x] Cluster Cost: allocation, OpenCost prices, savings, right-sizing, budgets, sleep schedules, GPUs (ADR 0060 to 0066)
- [ ] Right-sizing without a restart (in-place resize)
- [ ] Budgets per label and digests per team
- [ ] Use a connected metrics source for right-sizing

**Automate and assure**
- [x] Automatic fixes for five kinds, per project (ADR 0070)
- [x] Runtime ranking, pinned scanners, supply chain, policies, AI workloads (ADR 0071 to 0074, 0076)
- [x] Evidence packs and the record of AI tool calls (`ee/`, ADR 0075, 0077)
- [ ] The 1.0 promises: open items in [1.0-promises.md](1.0-promises.md)
- [ ] Policy drafts as pull requests

**KubeiQ Cloud**
- [ ] `deploy/cloud` on a Kubernetes target
- [ ] A first instance on a real host with HTTPS and the egress firewall
- [ ] Request limits at the proxy for hosted instances

## Later — Cluster Doctor features
- [x] "Explain" chat on each incident: ask follow-up questions with the incident's evidence as context
- [x] Incident reports: Slack message, Markdown post-mortem and PDF from the browser
- [x] Public share page for an incident report (ADR 0029)
- [x] Registry tag lookup for images that cannot be pulled: optional, public registries only (ADR 0030)
- [x] One-command Job re-run, also for CronJobs and manual selectors (tested on Kubernetes 1.37)

## Later — LLM configuration
- [x] Provider picker in the UI (model, endpoint, key) instead of env vars only
- [x] Daily token budget: tokens used per day and a cap in Settings, AI Model (`agent/budget.py`)
- [ ] Per-organization LLM keys and model settings (Enterprise)
- [x] Model routing: a cheaper/faster model for simple tasks (summaries, explanations), the strong model for investigations

## Later — Learning loop
- [x] Record which incidents go to the AI and its conclusions; promote frequent conclusions to new rules

## Later — Pro / Enterprise (`ee/`)
- [x] License key validation & feature flags (ADR 0020)
- [x] Lift the free limits with a license (`auth/plan.py`)
- [ ] Create the production signing key and add its public key (`ee/README.md`)
- [ ] Final text of `ee/LICENSE`, then ship `ee/` in the published backend image
- [x] Custom roles and fine-grained access beyond viewer/editor (ADR 0036)
- [x] Sign in with Google (core, ADR 0013), invite only: admins allow an email with a role (Admin, Editor, Viewer)
- [x] SSO: OpenID Connect, SAML, LDAP / Active Directory, group to role and project mapping (ADR 0031)
- [ ] Try SSO with real providers: Entra ID, Okta, Keycloak, Active Directory, OpenLDAP
- [x] Audit log export, retention and live stream (ADR 0033)
- [x] KubeiQ Cloud: one KubeiQ per customer, hosted mode, `deploy/cloud` for Compose (ADR 0085)
- [ ] True multi-tenant hosting (steps in ADR 0085), only when the cost of an instance matters
