<p align="center">
  <img src="docs/assets/banner.jpg" alt="KubeiQ" width="100%">
</p>

<h3 align="center">Find out why your Kubernetes workloads break, and get the exact command to fix them.</h3>

<p align="center">
  Open-source, self-hosted AI for Kubernetes operations. One install, every tool, any model.
</p>

<p align="center">
  <a href="https://github.com/Ahmedwagdymohy/KubeiQ/actions/workflows/ci.yml"><img src="https://github.com/Ahmedwagdymohy/KubeiQ/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-Apache--2.0-0e8fa8" alt="License: Apache-2.0"></a>
  <img src="https://img.shields.io/badge/python-3.12-0e8fa8" alt="Python 3.12">
  <img src="https://img.shields.io/badge/next.js-16-0b1115" alt="Next.js 16">
  <a href="https://github.com/Ahmedwagdymohy/KubeiQ/stargazers"><img src="https://img.shields.io/github/stars/Ahmedwagdymohy/KubeiQ?style=flat&color=0e8fa8" alt="GitHub stars"></a>
</p>

<p align="center">
  <a href="#quick-start">Quick Start</a> ·
  <a href="#products">Products</a> ·
  <a href="#how-it-works">How It Works</a> ·
  <a href="#configuration">Configuration</a> ·
  <a href="docs/user/README.md">Docs</a> ·
  <a href="docs/ROADMAP.md">Roadmap</a> ·
  <a href="CONTRIBUTING.md">Contributing</a>
</p>

<p align="center">
  <img src="docs/assets/doctor-incident-dark.jpg" alt="Cluster Doctor showing a root cause, the fix command and how to check it" width="100%">
</p>

## Why KubeiQ

A pod is in `CrashLoopBackOff` at 3 a.m. You open a terminal, run `describe`, read events, pull
previous logs, check the ConfigMap, then the Secret. KubeiQ does that walk for you and answers with
one line and one command:

```text
payment  Deployment in kubeiq-demo                                        94% sure
Environment variable DATABASE_URL is missing

$ kubectl set env deployment/payment DATABASE_URL=<database-url> -c app -n kubeiq-demo
$ kubectl rollout status deployment/payment -n kubeiq-demo --timeout=120s
```

- **Root cause, not symptoms.** One line naming the exact resource and setting, with the evidence
  behind it and a confidence score.
- **Commands you can paste.** Filled with your real names and values. Placeholders only for what
  KubeiQ cannot know, named for what they hold.
- **Proof it worked.** Every fix comes with the commands that verify it on the workload.
- **Yours to run.** Self-hosted, read-only by default, secrets masked before any model sees them,
  and it works with any model or with no model at all.

> [!NOTE]
> KubeiQ is in active development. The core is usable today; see the [roadmap](docs/ROADMAP.md)
> for what is next and the [user guide](docs/user/README.md) for how to run it.

## New in 0.6.0

- **KubeiQ Agent.** For private clusters KubeiQ cannot reach. One command installs a small agent that
  connects out to KubeiQ: no open port, read-only, no credentials stored. See
  [Private Clusters Through the Agent](docs/user/connect-clusters.md#private-clusters-through-the-agent).

## New in 0.5.0

- **Cluster Security.** A fourth product: Trivy and Kubescape results in one ranked list, image
  vulnerabilities, NSA-CISA, MITRE ATT&CK and CIS compliance, network coverage, scheduled scans and
  what is new since the last one, and a check for manifests before they reach a cluster. The scanners
  can only read. See [Cluster Security](docs/user/cluster-security.md).
- **From the cause to the end of the incident.** What Changed shows the rollout or edit that came
  just before. Apply Fix makes the fixes the rules know exactly, after your review and with undo.
  Team Memory opens a returning problem with what fixed it last time. Reports go out as a Slack
  message, Markdown, a PDF or a public link.
- **Alert Intake.** Alertmanager, PagerDuty and Opsgenie alerts start an investigation. See
  [Alert Intake](docs/user/alert-intake.md).
- **AI tools can ask KubeiQ.** A read-only [MCP server](docs/user/mcp.md) for Claude Code, Cursor and
  others, and personal API tokens.
- **Cluster Manager and Map.** Helm releases, Blast Radius before a change, port-forward commands, a
  Namespace Overview, and a map that stays fast on large clusters.
- **Your install.** Two-factor sign-in, several AI connections with costs and a daily budget, EKS and
  AKS through a cloud identity, and a choice of which products run.

SAML and LDAP sign-in, custom roles and activity export are in [`ee/`](ee) for the Pro and Enterprise plans,
which are not on sale yet. Everything new is in the [changelog](CHANGELOG.md).

Coming from 0.4? Read
[Upgrading from 0.4](docs/user/backup-and-upgrade.md#upgrading-from-04).
Coming from 0.3.0? Read
[Upgrading from 0.3.0](docs/user/backup-and-upgrade.md#upgrading-from-030).

## Quick Start

You need **Docker** (with Compose v2), **git** and a **kubeconfig** for the clusters you want to
read. Then run:

```bash
curl -fsSL https://raw.githubusercontent.com/Ahmedwagdymohy/KubeiQ/main/deploy/install.sh | sh
```

The installer clones KubeiQ into `~/kubeiq`, generates a master key and the database password,
pulls the images and starts everything with Docker Compose. When it finishes:

1. Open **http://localhost:3000** (or this server's address) and sign in as `admin` with the
   master key the installer prints (it is also saved as `KUBEIQ_MASTER_KEY` in
   `~/kubeiq/backend/.env`). The first sign-in walks you through creating a project and adding
   its clusters. The free plan has no user limit and includes 1 project and 5 clusters.
2. Open **Cluster Doctor**, pick a cluster and a namespace, and run an investigation.
3. Optional: open **Settings** to add an AI model, connect more clusters, set up alerts and
   invite your team.

The full walk-through is in [Install](docs/user/install.md).

| Task | Command |
|------|---------|
| Use another port | `export KUBEIQ_PORT=3001` before running the installer |
| Serve over HTTPS | `export KUBEIQ_DOMAIN=kubeiq.example.com` (DNS pointing at the server, ports 80 and 443 open) |
| Install a release | `export KUBEIQ_REF=v0.6.0` |
| Update | Run the installer again |
| Logs | `cd ~/kubeiq && docker compose logs -f` |
| Stop | `cd ~/kubeiq && docker compose down` |
| Uninstall | `curl -fsSL https://raw.githubusercontent.com/Ahmedwagdymohy/KubeiQ/main/deploy/uninstall.sh \| sh` (asks first; `--keep-data` to come back later) |
| Run from a clone | `docker compose up --build` |

To run KubeiQ on Kubernetes instead, use the Helm chart: [Install on Kubernetes](docs/user/helm.md).

### Running in Production

The installer sets up a production stack, not a demo:

- **One entry point.** A Caddy proxy serves the app and the API on one port. The API and the
  database are not published. Set `KUBEIQ_DOMAIN` and Caddy gets a Let's Encrypt certificate.
- **Postgres** with its own volume. To use your own Postgres, set `KUBEIQ_DATABASE_URL` in
  `~/kubeiq/.env`.
- **Generated secrets**, kept across updates: the master key and the encryption key for saved AI
  keys and kubeconfigs in `backend/.env`, the database password in `.env`. Both files are
  readable only by you.
- **Updates** pull the new images and apply database migrations on start.

Back up the database and the two env files (without the encryption key, saved secrets cannot be
read):

```bash
cd ~/kubeiq
docker compose exec -T postgres pg_dump -U kubeiq kubeiq | gzip > kubeiq-$(date +%F).sql.gz
cp .env /path/to/backups/compose.env
cp backend/.env /path/to/backups/backend.env
```

More in [Backup and Upgrade](docs/user/backup-and-upgrade.md).

### Connect Your Clusters

KubeiQ reads the clusters in your kubeconfig (`~/.kube`). For anything else, open
**Settings › Clusters**:

- **Any cluster (GKE, EKS, AKS, minikube, kind, on-prem).** Settings shows one command with a
  one-time code. Run it where `kubectl` already reaches the cluster: it creates a read-only service
  account for KubeiQ (no access to Secrets), hands it to KubeiQ, and the cluster appears in your
  project. KubeiQ never gets your own credentials. When KubeiQ and minikube or kind run in Docker on
  the same machine, the command links their networks.

  Without network access to KubeiQ, the published script prints a kubeconfig to add in Settings:

  ```bash
  curl -fsSL https://raw.githubusercontent.com/Ahmedwagdymohy/KubeiQ/main/deploy/connect.sh \
    | sh -s -- --name prod > kubeiq-prod.yaml
  ```

  Add `--changes` to allow the changes Cluster Manager offers; run it with `--remove` to revoke.
- **GKE, EKS and AKS, with KubeiQ running in the same cloud.** Under **Cloud Identity**, enter a
  Google Cloud project, an AWS region or an Azure subscription. KubeiQ finds the clusters with the
  identity of its machine, so no key is stored and every request carries a short-lived token.
  **Check Access** shows each cluster's state and the exact read-only commands for anything missing.
  AKS clusters need Microsoft Entra ID.

Every method, the read-only role and what is refused in an uploaded kubeconfig are described in
[Connect Clusters](docs/user/connect-clusters.md).

### Try It on Broken Workloads

[`examples/broken-workloads`](examples/broken-workloads) holds 18 intentionally broken workloads
(missing env vars, a bad image tag, OOM kills, a wrong readiness port, a Service selector typo, a
missing StorageClass, an exceeded quota, an unreachable admission webhook and more). Apply them
to a test cluster and let Cluster Doctor find every one:

```bash
kind create cluster --name kubeiq-dev
kubectl apply -f examples/broken-workloads/
```

The same workloads are the release gate: a test applies them to a kind cluster and checks every
root cause and fix command with no model. See
[the gate](examples/broken-workloads/README.md#the-gate).

## Products

Every product ships in the same install and shares your clusters, users and AI settings.

### Cluster Doctor

The AI troubleshooting agent. It collects evidence, recognizes known failures in seconds, sends
an agent after the unclear ones, and returns the root cause, fix steps, exact commands, the checks
that prove the fix, why it happened and how to prevent it. Investigations stream live and every
result has a shareable link.

### Cluster Map

<img src="docs/assets/map-overview-dark.jpg" alt="Cluster Map with broken apps in red" width="100%">

A live picture of your namespace: every workload, pod, service, ingress, volume claim, ConfigMap
and Secret reference, how they connect, and which ones are broken with a one-line reason. Select a
broken resource and **Investigate** opens Cluster Doctor on it. Built on the resource map of
[Headlamp](https://github.com/kubernetes-sigs/headlamp) (see [`NOTICE`](NOTICE)).

### Cluster Manager

<img src="docs/assets/manager-logs-dark.jpg" alt="Cluster Manager with live pod logs" width="100%">

Browse every resource kind your cluster serves, custom resources included. Read YAML, events and
live pod logs (including the run before the last crash). Admins can turn on changes such as scale,
restart, drain, delete, editing YAML with a diff and a terminal in a container: limited to project
editors, confirmed in the UI and recorded in the activity log. See
[Cluster Changes](docs/user/cluster-changes.md).

### Cluster Security

<img src="docs/assets/security-dark.jpg" alt="Cluster Security with a score, findings by severity and the highest risks" width="100%">

Misconfigurations, risky permissions, vulnerable images and compliance in one list, ranked by what is
reachable and what runs as root. Trivy and Kubescape do the checking, behind a proxy that refuses every
write and every Secret. See [Cluster Security](docs/user/cluster-security.md).

### Cluster Cost (Preview)

What a cluster costs a month and what is wasted, by namespace and workload, with right-sizing you can apply
and take back, budgets, and sleep schedules for namespaces that are not production. Every amount is an
estimate and says what it rests on. See [Cluster Cost](docs/user/cluster-cost.md).

### Upgrade Advisor

What the next Kubernetes version would break in your cluster: removed API versions still in use, nodes too
far behind, and add-ons that do not support it. See [Upgrade Advisor](docs/user/upgrade-advisor.md).

### Watch and Alerts

Scheduled scans keep incidents with their root cause and history, and send them to Slack,
Microsoft Teams, Discord, Telegram, email or a signed webhook, with a cooldown, quiet hours and
rules per cluster. See [Watch and Alerts](docs/user/watch-and-alerts.md).

### Insights and the Assistant

Timeline shows what happened in a cluster in one feed, and Pod Distribution how evenly pods
spread across nodes. With a model configured, the assistant answers questions about the cluster
in scope with read-only tools, inside the namespaces you may read.

## What It Detects

Known failures are recognized by deterministic detectors before any model is involved:

| Area | Failures |
|------|----------|
| Containers | `CrashLoopBackOff`, `OOMKilled`, missing env vars, failed init containers |
| Images | `ImagePullBackOff`, bad tags, registry auth |
| Config | Missing ConfigMaps, Secrets and keys |
| Scheduling | `Pending` pods, requests no node can fit |
| Health | Failing readiness and liveness probes |
| Rollouts | Stuck rollouts, failed Jobs, Jobs stopped at their deadline, CronJobs that do not start |
| Network | Service selectors that match no pods, DNS failures, CoreDNS down, an Ingress to a missing Service |
| Nodes | `NotReady` nodes, node pressure, evicted pods |
| Storage | Pending volume claims, a missing StorageClass, volumes that cannot be mounted |
| Admission | ResourceQuota and LimitRange rejections, a missing ServiceAccount, admission webhook failures and denials, Pod Security violations |
| Access | RBAC Forbidden in app logs, with the Role and RoleBinding that grant it |
| Autoscaling | An HPA with a missing target, without metrics, or at its maximum |
| Certificates | cert-manager certificates that expired or are about to |

Anything the detectors cannot explain goes to the AI agent, so an unhealthy pod is never reported
as fine. The full list, with the fix each one offers, is in
[What Cluster Doctor Finds Without a Model](docs/user/reference-detectors.md).

## How It Works

```mermaid
flowchart LR
    A[Your clusters] -->|read-only| B[Collectors<br/>pods, events, logs,<br/>workloads, services, nodes]
    B --> C[Redaction<br/>secrets masked]
    C --> D{Detectors}
    D -->|known failure| F[Root cause<br/>fix commands<br/>verify commands]
    D -->|unclear| E[AI agent<br/>read-only tools]
    E --> F
    F -->|live over SSE| G[KubeiQ UI]
```

1. **Collect.** Read-only collectors gather bounded evidence through the official Kubernetes
   Python client. Secrets are read as metadata only.
2. **Redact.** Passwords, tokens and keys are masked before anything can reach a model.
3. **Detect.** Deterministic detectors recognize known failures and group symptoms under one
   root cause.
4. **Investigate.** For the rest, a tool-calling agent checks logs, configs and related resources.
   Its output is schema-validated.
5. **Fix.** Commands are built from the evidence, with your real names, plus the checks that prove
   the fix.

More in [docs/architecture.md](docs/architecture.md) and the
[architecture decisions](docs/adr/).

## Configuration

Most settings live in the app under **Settings**: the AI connections, which model does
what and the daily budget, clusters, Watch and notifications, the cluster changes switch, users, projects and the
activity log. Saved values override environment variables, and secrets are encrypted at rest.

### AI Models

KubeiQ talks to models through [LiteLLM](https://github.com/BerriAI/litellm), so any provider it
supports works. Without a model, KubeiQ still finds known failures and gives you the fix. What is
sent to a model and what is masked is described in [AI Model](docs/user/ai-model.md).

| Provider | Example model |
|----------|---------------|
| OpenAI | `openai/gpt-4.1` |
| Anthropic | `anthropic/<model-id>` |
| OpenRouter | `openrouter/<vendor>/<model>` |
| Google Gemini | `gemini/<model>` |
| Azure OpenAI | `azure/<deployment>` |
| AWS Bedrock | `bedrock/<model-id>` |
| Ollama (local) | `ollama/llama3.1` |
| LiteLLM proxy, vLLM, LM Studio | `<model-alias>` or `openai/<model-alias>` |

### Environment Variables

Set in `~/kubeiq/backend/.env` (see [`backend/.env.example`](backend/.env.example) for all of them):

| Variable | Purpose |
|----------|---------|
| `KUBEIQ_MASTER_KEY` | Admin sign-in and API key. Generated on first start when empty |
| `KUBEIQ_LLM_MODEL` | Default model, for example `openai/gpt-4.1`. Empty means rules only |
| `KUBEIQ_LLM_API_KEY` | Key for the model provider |
| `KUBEIQ_LLM_API_BASE` | Endpoint for Azure, Ollama or a LiteLLM proxy |
| `KUBEIQ_KUBECONFIG` | Path to a kubeconfig. Defaults to `~/.kube/config` |
| `KUBEIQ_DATABASE_URL` | Postgres URL. Docker uses its own Postgres; SQLite is used outside Docker when empty |
| `KUBEIQ_SECRET_KEY` | Encrypts saved AI keys and kubeconfigs. Generated by the installer; keep it stable |
| `KUBEIQ_LLM_DAILY_TOKENS` | Model tokens KubeiQ may use per day (UTC). `0` means no cap |
| `KUBEIQ_LLM_DAILY_COST` | The same in US dollars, for models whose price is known. `0` means no cap |
| `KUBEIQ_APP_URL` | KubeiQ's own address, so alerts link back to it |
| `KUBEIQ_ALLOW_PRIVATE_WEBHOOKS` | `true` lets notification webhooks reach addresses inside your network |

API clients can authenticate with `Authorization: Bearer <master-key>`, on the same address as the
app (for example `http://localhost:3000/api/v1/clusters`).

## Security

- **Read-only by default.** KubeiQ needs only read access. Ready-made RBAC lives in
  [`deploy/rbac`](deploy/rbac): `kubeiq-readonly.yaml`, plus `kubeiq-changes.yaml` if you enable
  changes.
- **Secret values are never read.** Secrets are fetched as metadata only.
- **Redaction before any model call.** Logs and evidence are masked before they leave KubeiQ.
- **Kubeconfigs cannot run programs.** Uploaded files that log in through `exec` or an
  `auth-provider`, or that point to files on disk, are refused.
- **Changes are opt-in.** An admin switch, project editors only, a confirmation in the UI and an
  audit record for every attempt.
- **Invite only.** Admins allow people by email under **Settings › Users**, with a role (Admin,
  Editor or Viewer). Nobody else can sign in.
- **Sign in with Google** (optional). Set it up under **Settings › Sign-In** with your own OAuth
  client; allowed people then sign in with their Google account, without a password.
- **Access by project.** Users see only the clusters and namespaces of their projects, as viewers
  or editors. Every API route checks it.

Found a vulnerability? Please report it privately through
[GitHub security advisories](https://github.com/Ahmedwagdymohy/KubeiQ/security/advisories/new)
rather than a public issue. [`SECURITY.md`](SECURITY.md) has the policy and the security model.

## Development

```bash
# Backend: FastAPI on Python 3.12 with uv
cd backend && uv sync
uv run uvicorn kubeiq.main:app --reload    # http://localhost:8000

# Frontend: Next.js
cd frontend && pnpm install && pnpm dev    # http://localhost:3000

# Everything CI runs
make check
```

[`CLAUDE.md`](CLAUDE.md) is the working guide: repository layout, commands and engineering rules.

| Path | What lives there |
|------|------------------|
| [`backend/`](backend) | FastAPI service: collectors, detectors, agent, investigations, auth |
| [`frontend/`](frontend) | The self-hosted app (Next.js, Tailwind, React Query) |
| [`website/`](website) | The marketing site |
| [`deploy/`](deploy) | Installer and RBAC |
| [`cli/`](cli) | The `kubeiq` command line and kubectl plugin (Go) |
| [`examples/`](examples) | Broken workloads: the release gate and the public scoreboard |
| [`docs/`](docs) | The [user guide](docs/user/README.md), architecture, roadmap, ADRs, design system |
| [`ee/`](ee) | Commercial features (separate license) |

## Roadmap

Highlights from [docs/ROADMAP.md](docs/ROADMAP.md):

- [x] Cluster Doctor, Cluster Map, Cluster Manager and Cluster Security
- [x] Users, projects, master key sign-in and an activity log
- [x] Opt-in, audited cluster changes
- [x] A terminal, files and YAML edit with a diff in Cluster Manager
- [x] Port-forward commands and Helm releases in Cluster Manager
- [x] Apply Fix, What Changed, Team Memory and Alert Intake
- [x] API tokens and a read-only MCP server
- [x] KubeiQ Agent for private clusters
- [x] Helm chart, a command line and a kubectl plugin
- [x] Cluster Cost and Upgrade Advisor
- [x] Metrics, logs, Git and runbooks as evidence
- [x] Sign in with Google
- [ ] Pro and Enterprise plans on sale (custom roles, SAML, LDAP and audit export are built)
- [x] Scheduled scans (Watch) and alerts
- [x] Incident reports: a Slack message, Markdown and PDF

## Contributing

Contributions are welcome. Read [CONTRIBUTING.md](CONTRIBUTING.md), check the
[roadmap](docs/ROADMAP.md), and open an issue before large changes. Commits follow
[Conventional Commits](https://www.conventionalcommits.org/), and `make check` must pass.

If KubeiQ saves you a late night, a star helps others find it.

## License

KubeiQ is open core. Everything outside [`ee/`](ee/) is licensed under [Apache-2.0](LICENSE).
Code in [`ee/`](ee/) is under the [KubeiQ Enterprise License](ee/LICENSE) and is enabled with a
license key.

## Acknowledgements

Cluster Map builds on the resource map of [Headlamp](https://github.com/kubernetes-sigs/headlamp),
a Kubernetes SIGs project (Apache-2.0). See [`NOTICE`](NOTICE).
