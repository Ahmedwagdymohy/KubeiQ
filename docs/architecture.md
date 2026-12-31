# Architecture

## Platform shape (ADR 0006)

KubeiQ is **one platform with one install**; products are modules inside it.

```
 kubeiq.pages.dev (website/)                Self-hosted KubeiQ (one install)
 ┌──────────────────────┐                   ┌──────────────────────────────────────────────┐
 │ Landing · Products   │  Get Started      │  App (frontend/)  Overview · sidebar         │
 │ Pricing · Install ───┼──────────────────▶│     /doctor · /map · /manager · insights     │
 └──────────────────────┘  one command      │  Platform (backend/)                         │
                                            │     clusters · collectors · LLM · redaction  │
                                            │     detectors · agent · health · watch       │
                                            │     notifications · auth · persistence       │
                                            │  Product modules: map · manager · insights   │
                                            └──────────────────────────────────────────────┘
```

- **Platform code** is shared by every product. **Products** add routes, UI and logic on top and
  never import each other.
- Cluster Doctor's engine (collectors, detectors, the agent) is platform code: Watch, the health
  verdict and the Cluster Map reuse it.
- The KubeiQ Agent, which runs in the cluster, is another way to reach a cluster, not a separate product.

## Overview

```
┌──────────────┐  HTTPS / SSE   ┌────────────────────────── KubeiQ Server ───────────────────────────┐
│   Frontend   │ ─────────────▶ │  API (FastAPI)                                                     │
│  (Next.js)   │ ◀───────────── │    │                                                               │
└──────────────┘   progress     │    ▼                                                               │
                                │  Investigation Service ──▶ Job runner (in-process → Redis workers) │
                                │    │                                                               │
                                │    ├─▶ Collectors (read-only, bounded) ──┐                         │
                                │    │                                     ▼                         │
                                │    ├─▶ Detectors (deterministic rules)   Redaction                 │
                                │    │                                     │                         │
                                │    └─▶ AI Agent (tool calling) ◀─────────┘                         │
                                │           │  LiteLLM                                               │
                                │    Persistence (Postgres / SQLite)                                 │
                                └────────────┬───────────────────────────────┬───────────────────────┘
                                             │ ClusterSource                 │
                              ┌──────────────▼─────────┐        ┌────────────▼─────────────┐
                              │ Kubeconfig source      │        │ Agent source (ADR 0017)  │
                              │ direct K8s API access  │        │ in-cluster agent dials   │
                              └──────────────┬─────────┘        │ out; no open ports       │
                                             ▼                  └────────────┬─────────────┘
                                     Kubernetes clusters  ◀──────────────────┘
```

## Investigation flow

1. `POST /api/v1/investigations {cluster, namespace?, target?}` → returns `investigation_id` immediately.
2. Client subscribes to `GET /api/v1/investigations/{id}/events` (SSE).
3. Job runs:
   1. **Collect** — pods, events, deployments, services/endpoints scoped to the request; logs only for unhealthy containers, capped by lines/bytes.
   2. **Detect** — deterministic detectors produce `Finding`s with evidence references. Obvious cases are resolved here without an LLM.
   3. **Reason** — the agent receives findings + summarized evidence and may call read-only tools (`get_pod`, `get_logs`, `get_events`, `describe_deployment`, ...) to dig deeper.
   4. **Diagnose** — schema-validated `Diagnosis`: root cause, explanation, fix steps, commands, prevention, confidence + supporting evidence.
      Commands are split by `detectors/commands.py` into **fix** commands (change the cluster) and **verify**
      commands that check the workload (`rollout status`, `get pods -l ...`), never a pod name the fix replaces.
4. Result persisted; final SSE event emitted.

## Inside the pipeline: collectors → detectors → diagnosis

One simple rule: **collectors fetch, detectors think.**
Collectors talk to Kubernetes but make no decisions. Detectors make decisions but never talk to Kubernetes.

```
 Request (cluster, namespace?, target?)
      │
      ▼
 ┌─ 1. COLLECT ───────────────────────────────┐   talks to Kubernetes (read-only)
 │  Pods · Events · Workloads · Services ·    │   run in parallel
 │  Nodes  ──▶ then Logs (only broken pods)   │
 └────────────────────┬───────────────────────┘
                      ▼
 ┌─ 2. REDACT ────────────────────────────────┐   strip passwords, tokens, keys
 └────────────────────┬───────────────────────┘
                      ▼
            Evidence Bundle (one tidy package)
                      │
 ┌─ 3. DETECT ────────▼───────────────────────┐   pure rules, no network
 │  CrashLoop · OOM · ImagePull · Pending ·   │
 │  Probes · Rollout · Service selector       │
 └────────────────────┬───────────────────────┘
                      ▼ Findings
 ┌─ 4. CORRELATE ─────▼───────────────────────┐   group duplicates, find cause vs symptom
 └────────────────────┬───────────────────────┘
                      ▼ Incidents
          ┌───────────┴────────────┐
     cause is clear           cause is unclear
          │                        │
   Diagnosis directly        5. AI AGENT digs deeper
          └───────────┬────────────┘   with read-only tools
                      ▼
                  Diagnosis
```

### 1. Collectors — gather the facts

| Collector | Looks at | Keeps (only what matters) |
|-----------|----------|---------------------------|
| Pods | all pods in scope | status, restart count, last exit code/reason, image, limits, probes, env var *names* |
| Events | recent warning events | reason, message, how often, when |
| Workloads | Deployments, StatefulSets, DaemonSets | desired vs ready replicas, rollout conditions |
| Services | Services + endpoints | selector, how many pods actually match |
| Nodes | nodes | pressure conditions, taints, free capacity |
| Logs | **only unhealthy containers** | last ~200 lines of current *and previous* run, error lines first |
| Extras | volume claims and StorageClasses, Jobs, CronJobs, autoscalers, Ingresses, admission webhook configurations, cert-manager Certificates | phase, conditions, targets, backends, expiry dates (from the Certificate's status, never the Secret) |

- If one collector fails (e.g. no permission to read nodes), the others still run. The gap is recorded and lowers confidence.
- Each collector reports progress ("Pods: 148 checked, 3 unhealthy") — this is what the live UI shows.
- Every item gets an ID like `Pod/default/payment-7f9` so later steps can point back to their evidence.

### 2. Redact — protect secrets
Passwords, tokens, API keys and connection strings are masked **before** evidence moves on. Nothing downstream — including the AI — ever sees them.
Every message is masked once more in `LiteLLMClient.complete`, the single place a model is called, whatever built it.

### 3. Detectors — recognize known failures
Each detector is a small rule: *look at the evidence bundle, return findings*. No network calls, so each one is easy to test with sample data. What a rule needs from outside is an
evidence step before it: the tags a public registry has (`registries/`, off by default, ADR 0030).

| Detector | Notices | Narrows the cause by |
|----------|---------|----------------------|
| CrashLoop | container keeps restarting | exit code + known log patterns (missing env var, connection refused, ...) |
| OOM | container killed for memory | its memory limit — cause is certain |
| ImagePull | image can't be pulled | event text: wrong tag vs. missing credentials vs. registry unreachable |
| Pending | pod never scheduled | not enough CPU/memory, node selector, taints, unbound volume |
| Probes | readiness/liveness failing | which probe, how often |
| Rollout | deployment stuck | links to the new pods that are failing |
| Selector | service has no endpoints | finds pods with *almost* matching labels (likely typo) |
| Storage | claim never binds, volume cannot be mounted | missing StorageClass, no default class, missing ConfigMap/Secret/claim |
| Admission | pods the API server refuses (no pod exists) | the controller's `FailedCreate` event: quota, LimitRange, missing ServiceAccount, webhook, Pod Security |
| RBAC | app answered with Forbidden | the log line: which ServiceAccount, verb and resource |
| Jobs | Job failed or hit its deadline, CronJob not starting | the Job's log line or failure reason, the CronJob's events |
| Autoscaler | HPA cannot scale | missing target, no metrics, at its maximum |
| Ingress, certificates | route to a missing Service, cert-manager certificate expiring | Services in the namespace, the Certificate's status |
| Evictions, cluster DNS | pods evicted by a node, CoreDNS not ready | the eviction message, the CoreDNS Deployment |

What each one offers as a fix is listed in [user/reference-detectors.md](user/reference-detectors.md).

A finding looks like: *"Pod payment-7f9 is CrashLoopBackOff (12 restarts). Likely cause: DATABASE_URL missing. Evidence: BackOff event, log line 41."*

**Safety net:** after all detectors run, a catch-all turns every unhealthy pod that no detector
explained into a finding with unknown cause. Unknown causes go to the AI agent (or are reported
as unexplained without an LLM). An unhealthy pod is never dropped, so KubeiQ never reports
"healthy" while something is broken. A guard test enforces this.

**The gate:** `examples/broken-workloads` holds 18 broken workloads and `expected.yaml`, the root
cause and fix command each must get with no model. `backend/tests/e2e/test_examples.py` applies
them to a kind cluster, checks every diagnosis, runs the fixes and waits for recovery. CI runs it.

### 4. Correlate — one problem, not twenty alerts
- **Group:** 5 crashing replicas of one Deployment → 1 incident.
- **Cause vs symptom:** Service has no endpoints ← pods not ready ← CrashLoop ← missing `DATABASE_URL`. The deepest clear cause is the root cause; the rest is listed as impact.

### 5. AI agent — only when needed
- **Clear cause** (OOM, wrong image tag, label typo): the diagnosis is built directly — fast, free, repeatable.
- **Unclear cause** (unknown error in logs, several competing signals): the AI gets *only that incident* plus read-only tools (`get_logs`, `get_events`, `describe_node`, ...) to investigate further.

This keeps AI cost low and answers focused, even on clusters with thousands of pods.

## Health, Watch and alerts

The same collect, detect and correlate steps run outside an investigation:

- **Health** (`health/`): one verdict per workload, *failing* (a critical incident) or *degraded*
  (a warning), kept apart from the connection state (Connected, Unreachable, No access). The
  status bar, Overview, Cluster Map and alerts all read it, so the counts agree.
- **Watch** (`watch/`): a loop scans every cluster in a project on a schedule (5 minutes by
  default) with rules only, and keeps the result as incidents (`watch_incidents`): first seen,
  last seen, resolved, and how often the same problem came back within 7 days. A model looks at a
  new unexplained incident only when an admin opts in, and within the daily budget
  (`agent/budget.py`, set aside and settled in `LiteLLMClient.complete`, the only model call).
- **Team Memory** (`memory/`, ADR 0025): when Watch resolves an incident, its signature
  (`memory/signature.py`) and what most likely ended it (`memory/fixes.py`, from What Changed and the
  activity log) go to `incident_memories`. `memory/service.py` is the only reader and filters every
  answer by who asks. `ai_conclusions` holds what the model concluded, for the rule candidates.
- **Models** (`settings/ai.py`, `agent/routing.py`): admins save several connections; a feature
  names its kind of task and gets the client for it, with an optional fallback (ADR 0026).
- **Alerts** (`notifications/`): once a minute the engine takes Watch's open incidents (the
  "workload keeps failing" rule, with root cause and fix command) plus one look per cluster for
  its connection, NotReady nodes and chosen warning events. It sends an alert when it starts,
  again after the cooldown, and when it is resolved. Its state is persisted (`alert_states`), so
  a restart neither repeats nor loses alerts.
- **Alert Intake** (`intake/`): alerts from Alertmanager, PagerDuty and Opsgenie, delivered with a
  source's own secret, are stored, matched to a workload by their labels and answered by one scan of its
  namespace. Their text is untrusted from end to end (ADR 0024).

## Confidence

Confidence is derived, not invented: it combines detector matches, agreement between detectors and
the LLM, and evidence coverage (e.g. logs available vs. missing). The LLM's self-reported score is
one input, never the only one.

## Security model

- Read-only Kubernetes permissions; Secret values never fetched.
- Redaction of tokens, passwords, keys, connection strings before LLM calls.
- LLM provider is user-controlled (can be fully local via Ollama).
- Cluster changes exist only in Cluster Manager and are off by default: an admin switch, admins
  and project editors only, a confirmation in the UI, and an audit record for every attempt,
  refused ones included (ADR 0009).
- Uploaded kubeconfigs cannot run programs: `exec`, `auth-provider` and file references are
  refused on upload and removed before a stored file is used.
- Notification webhooks cannot reach loopback, link-local or (unless allowed) private addresses.

The user-facing summary is in [`SECURITY.md`](../SECURITY.md).

## Scaling path

| Concern | MVP | Scale |
|---------|-----|-------|
| Jobs | in-process async tasks | Redis queue + worker pods |
| Storage | SQLite (local dev), Postgres (Docker) | Managed Postgres |
| Realtime | SSE from API process | SSE backed by Redis pub/sub |
| Clusters | kubeconfig | in-cluster agents over outbound tunnel |
| Tenancy | single org | `org_id` everywhere → managed multi-tenant SaaS |
