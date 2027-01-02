# Changelog

All notable changes to KubeiQ. Versions follow [Semantic Versioning](https://semver.org/).

## 0.7.0 — 2027-01-02

Two new products (Cluster Cost and Upgrade Advisor), KubeiQ on Kubernetes with Helm, a command line, and
investigations that read your metrics, logs, Git and runbooks. Read
[Upgrading from 0.6](docs/user/backup-and-upgrade.md#upgrading-from-06).

**Not tried on the real service yet:** the Helm chart and Upgrade Advisor on GKE, EKS and AKS; GitHub and
GitLab; Argo CD and Flux beyond one small local cluster; Loki, Elasticsearch and OpenSearch in production; Thanos, Mimir, VictoriaMetrics and Grafana Cloud; the chat
bot in a real Slack workspace or Teams team; the new alert senders; OpenCost; Kyverno and Kubescape's node agent.
They pass tests against stand-ins, and the app marks the newest ones Preview.
[Verified Environments](docs/user/verified-environments.md) lists where KubeiQ has run. Please open an issue if
one misbehaves.

**Not on sale yet:** Pro and Enterprise. No license key is accepted, and the published images do not contain
their features.

### Added

**Cluster Cost**, a new product (Preview)

- What a cluster costs a month as it runs now, by namespace, workload, label and node, with idle cost shown
  separately and totals across clusters. Every amount is an estimate from public list prices, your own price
  sheet or an OpenCost already in the cluster, and says which (ADR 0060, ADR 0061).
- Savings: nine checks for things that cost money and do nothing, each with its evidence. Right-Sizing: the
  request each container should have, from KubeiQ's own measurements, with how sure it is (ADR 0062).
- Apply a right-sizing recommendation after a review. KubeiQ watches the new pods and puts the old values back
  if they are killed for memory, keep restarting or do not fit. A ledger lists each change and its saving
  (ADR 0063).
- Budgets, cost anomaly alerts and a weekly digest, through your notification channels (ADR 0064).
- Sleep schedules: a namespace that is not production scales to zero outside its hours and comes back, with
  Wake Now. Never on a cluster labelled production (ADR 0065).
- Who holds the GPUs and what they cost, and why an autoscaler does not scale. Both only read (ADR 0066).

**Upgrade Advisor**, a new product (Preview)

- What blocks the next Kubernetes version: tools that still write removed API versions, node versions too far
  behind, and add-ons that do not support it. When something could not be read, the report says so and is not
  green (ADR 0044).

**Cluster Doctor**

- **Metrics as evidence.** Connect Prometheus or a compatible source per cluster. Diagnoses use CPU throttling
  and memory close to its limit, and Cluster Manager shows a workload's history (ADR 0042).
- **Log sources.** Earlier logs from Loki, Elasticsearch or OpenSearch, in a diagnosis and in a pod's logs
  (ADR 0056).
- **GitOps and Git.** Workloads, the map and incidents show the Argo CD or Flux app and the commit that delivered
  them. With a GitHub or GitLab connection, an incident names the pull request behind it, and a fix can be opened
  as a pull request. KubeiQ never merges (ADR 0050, ADR 0051).
- **Deployment verification.** Each rollout gets a verdict (healthy, regressed or inconclusive), an alert rule
  and one comment on its pull request (ADR 0052).
- **Automatic fixes** (Preview). KubeiQ can apply five kinds of fix its rules know exactly: a probe port, a memory
  limit, a Service selector, an autoscaler target and an Ingress backend. Off by default. An admin allows each kind
  per project, as "ask first" or "apply". Each is checked before, verified after, put back if it did not help, and
  recorded. Nothing an AI model suggests ever runs this way (ADR 0070).
- **Runbooks.** Your team's own steps beside the diagnosis they belong to. **Detector packs** add rules in YAML,
  without code (ADR 0058).
- **MCP sources.** Investigations can read from other systems' MCP servers, through read-only tools an admin
  allowed (ADR 0055).

**Cluster Security**

- **Accepted risks** with a reason and an end date. Nothing is hidden. Fixes that close many results are listed
  first, and reports already in the cluster are read (ADR 0057).
- **Loaded at runtime.** With Kubescape's node agent in the cluster, vulnerabilities whose package is really loaded
  are marked and can be shown alone (ADR 0071).
- **Supply chain.** Images that run, checked against the signers you name, an SBOM on request, and OpenVEX
  statements (ADR 0073).
- **Policies.** The Kyverno, Gatekeeper and Kubernetes admission policies in a cluster and what breaks them.
  KubeiQ drafts new policies and time-limited exceptions; you apply them (ADR 0074).
- **AI workloads.** Agents, MCP servers and model servers, and what each could reach (ADR 0076).

**Alerts and chat**

- **Chat bot.** `/kubeiq diagnose` in Slack and Microsoft Teams, with each channel tied to a project, and questions
  in the result's thread on Slack (ADR 0047).
- **Alert Intake** groups alerts about one problem into one investigation, and takes alerts from Grafana Alerting,
  incident.io, Rootly, Jira Service Management and Better Stack. There is a guide for moving from Opsgenie
  (ADR 0046).

**Install, connect and see more**

- **Helm chart** to run KubeiQ on Kubernetes, with an Ingress or Gateway and your own Postgres if you like
  (ADR 0028). See [Install on Kubernetes](docs/user/helm.md).
- **Command line.** `kubeiq diagnose` in a terminal or a pipeline, the same as a kubectl plugin, and `kubeiq local`
  to try KubeiQ on your machine (ADR 0045).
- **Fleet.** Every cluster at once: versions and add-ons, search by name, and how a namespace differs between two
  clusters (ADR 0053).
- **Cluster Manager** has readable views for cert-manager, KEDA, Karpenter, Gateway API and Argo Rollouts.
- **Headlamp plugin** that shows KubeiQ's diagnosis inside Headlamp (ADR 0059).
- **MCP server:** health, changes and security findings, sign-in from the AI tool (`KUBEIQ_MCP_OAUTH`, off by
  default), and changes a tool may propose and a person approves in KubeiQ (ADR 0054).
- **A public scoreboard** anyone can repeat. With rules only, KubeiQ finds the cause in 25 of 38 open scenarios,
  and in all 18 of the release gate it was built against (ADR 0041).
- **Sign in with your company's OpenID Connect provider**, on every plan. Admins allow people by email. Only an
  address the provider has verified counts, unless an admin decides otherwise (ADR 0039).
- **Hosted mode and `deploy/cloud`**, for running one KubeiQ per customer (ADR 0085).

**Pro and Enterprise**

- **Settings › License** shows what each plan adds and its price (ADR 0080).
- **Compliance evidence packs** (Enterprise): what KubeiQ recorded, sorted by NIS2, DORA and Cyber Resilience Act
  requirements. A mapping to evidence, never a verdict (ADR 0075).
- **Record of every AI tool call** (Enterprise), with who made it, also as OpenTelemetry (ADR 0077).

### Changed

- **A new look for the whole app.** A bar with search across the top, a menu grouped by what you came to do
  (Diagnose, Resources, Optimize), and pages that start with a title, their commands and the essentials.
  Workloads, Services and Storage have pages of their own; everything else is under All Resources. Overview
  lists what is failing by namespace. Links, pins and saved layouts keep working (ADR 0091).
- A Service whose Deployment is scaled to zero is now reported as that, as a warning. It used to be called a
  wrong selector.
- **The free plan has no user limit and includes 5 clusters** (was 3 users and 3 clusters). It still has one
  project (ADR 0038).
- SAML, LDAP and groups at your identity provider are part of Pro (was Enterprise).
- `KUBEIQ_CORS_ORIGINS` accepts only full origins. KubeiQ does not start with `*` or `null` in it.
- The read-only role reads more kinds, for GitOps, policies and add-ons. Nothing breaks without it. Still no
  Secrets.
- Status words and links are easier to read in the light theme, and keyboard focus is clearer.

### Security

- Text from a cluster (logs, events, annotations) is marked as data before a model reads it, and a command a model
  writes is shown only if a strict grammar accepts it, also in chat answers. Commands that print a Secret are never shown (ADR 0040).
- A security fix written by a model may change only what the finding is about.
- Secret masking takes time in proportion to the text, so a hostile log can no longer hold the server. It also masks
  private keys that were cut short, URL passwords right after a word or with an `@` in them, and random secrets right after `=`.
- On the cluster KubeiQ itself runs in, applied YAML may not ask for access to the node
  (`KUBEIQ_ALLOW_HOST_PODS_ON_HOME_CLUSTER`).
- Trivy and Kubescape are pinned by digest, and their signatures are checked when a version is pinned (ADR 0072).

### Fixed

- **Connect command:** when kubectl does not know the cluster, the command now lists the ones it knows
  and prints the same command with a name that works. When the cluster does not answer, it gives
  kubectl's reason and what to check. Before, both gave the same short message.
- **Add a cluster, minikube and kind:** a **Cluster name** field is shown, so a cluster with another
  name than the default connects with the copied command. kind now always names its cluster; before,
  the command used whichever one was current.
- **Add a cluster, GKE, EKS and AKS:** the cluster, region and project are fields that fill in the
  provider's command, in place of `<values>` to edit by hand.
- **Solid text:** text in the app and on the website no longer looks thin at 100% zoom, most of all on a
  Mac. Every weight is one step heavier in the app, and grey text is darker in the light theme.
- In Cluster Manager the name filter no longer slides under the details panel.

## 0.6.0 — 2026-12-31

Connect clusters KubeiQ cannot reach. Nothing has to be done before the upgrade; existing data is kept.
Read [Upgrading from 0.5](docs/user/backup-and-upgrade.md#upgrading-from-05).

**Not tried in the cloud yet:** the agent passes its end-to-end test on a local cluster that KubeiQ has
no access to. It has not run in a private GKE, EKS or AKS cluster, or behind a company proxy. Please open
an issue if it misbehaves there.

### Added

- **KubeiQ Agent for private clusters.** Settings, Clusters, Add, Agent gives one `kubectl apply`
  command with a one-time code. The agent runs in the cluster with read-only access (no Secrets),
  connects out to KubeiQ over one WebSocket and reconnects on its own; the cluster opens no port
  and KubeiQ stores no credentials for it, only hashes. Every product works through it, with log
  follows, watches, the terminal and security scans. Live status (connected, last seen, agent and
  Kubernetes versions), new install commands and revoke are in the cluster's Connection tab
  (ADR 0017). See [Private Clusters Through the Agent](docs/user/connect-clusters.md#private-clusters-through-the-agent).

### Fixed

- With SQLite, KubeiQ could fail to shut down when it stopped in the middle of a database call.

## 0.5.0 — 2026-12-27

Cluster Security, and everything between finding a cause and closing the incident. Nothing has to be
done before the upgrade; existing data is kept. Read
[Upgrading from 0.4](docs/user/backup-and-upgrade.md#upgrading-from-04).

**Not tried on the real service yet:** EKS and AKS sign-in on a real account, alerts from Alertmanager,
PagerDuty and Opsgenie, Falco, company sign-in with a real provider, and network coverage on clusters
with Calico, Cilium, Istio or Gatekeeper. They pass tests against stand-ins. Please open an issue if
one misbehaves.

**Not on sale yet:** features marked with a Pro or Enterprise license. No license key is accepted, and
the published images do not contain them.

### Added

- **Cluster Security.** A new product that scans a cluster with Trivy and Kubescape and turns the
  results into one ranked list: misconfigurations, risky RBAC and image vulnerabilities, with NSA-CISA,
  MITRE ATT&CK and CIS compliance. The same problem found by both scanners shows once. Findings on
  workloads that are reachable from outside, run as root or ship critical CVEs with a fix rank first;
  Kubernetes' own objects are hidden unless you ask. Fix with AI writes a patch and a complete
  `kubectl patch` command for the live object; KubeiQ never applies it. Scanners only read: a local
  proxy refuses every write, every Secret and exec, even with an admin kubeconfig, and the scan shows
  what it refused. Trivy and Kubescape are installed on first use at pinned versions checked against
  their checksums (ADR 0016).
- **Choose the products to run.** `KUBEIQ_PRODUCTS` in `backend/.env` takes a comma-separated list of
  `doctor`, `map`, `manager` and `security`; empty runs all of them, as before. A product that is off is
  gone from the app, the API and MCP, and does no work in the background. Nothing is deleted (ADR 0037).
- **Personal API tokens** (Settings, API Tokens): read-only, limited to your projects, with an end
  date and last use, shown once, revocable and recorded in Activity.
- **MCP server** at `/api/v1/mcp`: Claude Code, Cursor and other AI tools can investigate and read
  incidents, diagnoses, logs and objects within your access, with secrets masked (ADR 0018).
- **Company sign-in** (Enterprise license): OpenID Connect, SAML and LDAP / Active Directory, with groups mapped
  to roles and projects. People can connect the account they already have under Settings › Account (ADR 0031).
- **Custom roles** (Pro and Enterprise license): make roles between Viewer and Editor from 14 permissions,
  such as restart without a terminal or view without logs, and give them to project members or company
  groups. Viewer, Editor and Admin work as before. When a license ends, everyone keeps the role they
  have (ADR 0036).
- **Activity export, retention and live stream** (Enterprise license): download Activity as CSV or JSON Lines,
  choose how long it is kept, and send every new event to an HTTPS receiver (signed, retried until it
  arrives) or to KubeiQ's log. Without a license Activity is still kept until you clear it (ADR 0033).
- **Helm releases** in Cluster Manager: status, revisions, chart, objects with their health, and the commands
  to get out of a failed or stuck release. Values are never read. Without access to Secrets, releases are
  recognised by their objects (ADR 0034).
- **Port-forward**: a ready `kubectl port-forward` command for each port of a Service, pod or workload.
- **Cluster Security, network coverage**: which workloads network policies and Istio mutual TLS cover, also as a
  Network layer on the Cluster Map. It says "not known" where it cannot tell. OPA Gatekeeper's rules and
  violations are listed too (ADR 0032).
- **Cluster Security, scheduled scans**: daily, weekly or every few hours for each cluster, with the last and
  the next run on the page (ADR 0035).
- **Cluster Security, what is new** and what is fixed since the last scan, and one notification per scan for
  new critical findings and critical CVEs with a fix. If you saved notification rules before, turn it on
  under Settings, Notifications.
- **Cluster Security, node checks** from kube-bench, which you install yourself, shown as CIS Nodes under Compliance.
- **Runtime alerts from Falco** through falcosidekick, in Alert Intake and Cluster Security, linked to their workload.
- **Check manifests before they reach a cluster**: paste or upload Kubernetes YAML, Helm charts or Terraform, or
  use Check Security on an edit in Cluster Manager. Files are checked without a network and then deleted.
- **Private image registries**: save logins in Settings › Image Registries (encrypted, sent only to that
  registry) and scans read those images. Images that were not scanned are listed.
- **Public links** to incident reports: share a cleaned, read-only copy with people who have no account. Off
  until an admin allows it. Links expire after 1, 7 or 30 days, can be revoked and are recorded in
  Activity (ADR 0029).
- **Registry lookup**: when an image tag does not exist, KubeiQ can ask the public registry for the closest
  tag that does and suggest it in the fix. Off by default. It never uses pull secrets (ADR 0030).
- **EKS and AKS** clusters connect through the identity of the machine KubeiQ runs on, like GKE. KubeiQ finds
  the clusters of a region or subscription, stores no key, and shows the exact read-only commands for what
  is missing. AKS clusters need Microsoft Entra ID (ADR 0027).
- `connect.sh --user` and `--group` bind the read-only role to a user or group.
- **Several AI connections**: add, test, edit and remove them in Settings, and choose which one does
  investigations and which one simple work. An optional fallback asks the default model when the chosen
  one does not answer, and the result says which model answered. The saved model and environment
  variables keep working (ADR 0026).
- **AI usage and cost** per day, connection, kind of work and investigation, and a daily budget in US
  dollars (`KUBEIQ_LLM_DAILY_COST`) next to the one in tokens.
- An optional AI sentence in alerts, off by default.
- **Team Memory**: when a problem comes back, the diagnosis and the incident open with how it ended
  before, for example "Seen 3 times before. Last fixed on 12 Nov by raising the memory limit to 512Mi".
  Editors can add a note, and people see only what they may read. It is also in incident reports,
  alerts and MCP. **Rule Candidates** (Settings › Team Memory) lists AI conclusions that keep coming
  back for the same problem, for admins to copy or dismiss (ADR 0025).
- **Alert Intake**: Alertmanager, PagerDuty and Opsgenie can send their alerts to KubeiQ. Each alert
  starts one focused investigation of the workload it names, and the root cause shows on Overview, in
  Cluster Doctor and, if turned on, in your notification channels. Admins add sources under
  Settings › Alert Intake, each with its own secret, clusters, namespaces and label mapping. The AI
  model is off for alerts by default (ADR 0024).
- **Apply Fix**: Cluster Doctor can make the fixes its rules know exactly (image tag, missing
  variable, probe port, CPU and memory, Service selector, autoscaler target, Ingress backend). Review
  the change as the cluster would store it, apply it, see whether the problem is gone, and undo it
  within 24 hours. Off until an admin turns on Cluster Changes; project editors and admins only; every
  attempt is recorded; API tokens and MCP can never apply (ADR 0023).
- **Blast Radius**: Cluster Manager shows what a delete, drain, scale or restart affects before you
  confirm it: Services and routes, disruption budgets, pods that stop or move, autoscalers and volume
  claims (ADR 0021).
- **Namespace Overview** in Cluster Manager: workload health, usage against limits, quotas, default
  limits and recent warnings.
- Cluster Map groups by app, namespace, node or app label, and shows NetworkPolicies, Gateway API
  routes and StatefulSet volume claims. It stays fast on clusters with thousands of objects: it opens
  by namespace and draws the problems first.
- **Two-factor sign-in** for users with a password: codes from an authenticator app and ten one-time
  backup codes, under Settings, Account. Admins can require it for everyone with a password (Settings,
  Sign-In) and reset it for someone who lost their phone (Settings, Users). The master key never asks
  for a code, and API tokens are not affected (ADR 0022).
- **License keys**: an admin adds a Pro or Enterprise key in Settings, License (or
  `KUBEIQ_LICENSE_KEY`) to raise the user, project and cluster limits. Keys are checked on your server
  and nothing is sent anywhere. When a license ends everything stays on for 14 days; after that only
  adding more than Free allows is refused. Paid plans are not on sale yet, so this version accepts no
  keys (ADR 0020).
- **What Changed**: diagnoses and incidents show the rollout, ConfigMap edit, scaling or node change
  that came just before, who made it when it went through KubeiQ, and the commands to undo it. Works
  on the first scan; Watch keeps a 14-day journal (`KUBEIQ_CHANGE_JOURNAL_DAYS`, 0 turns it off).
  Secret and ConfigMap values are never stored (ADR 0019).
- **Incident reports** in Cluster Doctor: share an investigation or one issue as a Slack message, a
  Markdown post-mortem or a PDF, with first seen and resolved times from Watch.
- **Resize the columns** of any list in Cluster Manager by dragging or with the keyboard, saved per user and kind.
- **Edit Layout** on Overview: move cards and change their width, cluster cards included, with the mouse or
  the keyboard. Saved per user, with Reset Layout.
- Cluster Map cards show their pods as dots, the ones with problems first.

### Changed

- `POST /api/v1/auth/login` answers 202 when a user has two-factor sign-in on; send the code to
  `POST /api/v1/auth/login/code`.
- Resetting a user's password also revokes their API tokens.
- Cluster Security keeps the newest 10 scans whole. Older ones keep one score and its counts per day for 90 days.
- Google Cloud, AWS and Azure share one **Cloud Identity** section in Settings and on the welcome page. Cloud
  clusters without access have **Fix**, with the commands.
- If you run your own copy of `deploy/Caddyfile`, take `?Referrer-Policy` from the new one.
- The read-only role adds the policy kinds of Calico, Cilium, Istio and Gatekeeper, for network coverage.
- The read-only role adds `controllerrevisions` and `grpcroutes`. Apply it again on connected clusters
  to see changes of StatefulSets and DaemonSets from the first scan, and GRPCRoutes on the map.

### Fixed

- Codes in sign-in addresses are no longer written to the server log.
- Helm releases kept in ConfigMaps are treated like Secrets: Cluster Manager, the AI and MCP no longer return
  their content.
- On SQLite, event numbers are no longer reused after the activity log is cleared.
- A sign-in name with control characters is refused instead of causing a server error on Postgres.
- Quick changes to a saved preference could reach the server out of order.
- AI work running at the same moment could pass the daily token budget together.
- AI endpoints on cloud metadata addresses are refused, redirects are not followed, and refused forms are
  no longer repeated in error answers.
- The cluster list could fail when two requests saw a new cluster at the same moment.
- The server log no longer contains the questions sent to the AI model, its answers and parts of its key.
- The first scan that used the AI model could freeze KubeiQ for everyone for several seconds.
- Times in Users, Activity and other lists were off by your time zone on installs that use SQLite.
- The command that runs a failed Job again no longer loses Jobs with `manualSelector`, and runs a
  CronJob's Job from the CronJob as it is now.
- Resetting the workspace also removes incidents, security results, the change journal and alert state;
  they used to stay in the database.
- Over the cluster limit, a cluster that another project already holds can be connected to a second
  project.
- Text from a cluster can no longer mention a channel or disguise a link in Slack and Discord alerts,
  and secrets in event messages are masked before an alert is sent.

## 0.4.2 — 2026-12-26

A small fix release. Nothing has to be done before the upgrade, and there is no database migration.

### Fixed

- **A crash loop is explained even between two crashes.** When a scan landed in the moment a crashing
  container was running again, Cluster Doctor missed the cause and showed a vague warning. It now reads
  the log of the run that crashed, as it does at any other moment.
- Pages no longer flash and redraw on a slow connection, when their code arrives after the app's
  first requests are answered (a hydration error on six of the eight main pages).

## 0.4.1 — 2026-12-25

A security release. Upgrade if you turned cluster changes on and have editors who are limited to
some namespaces. Nothing else changes, and there is no database migration.

### Security
- **An editor limited to some namespaces could drain any node of that cluster**, by naming one of
  their namespaces in the request. Draining also evicts the pods of other namespaces. Cordon,
  uncordon and drain now need a project that covers the whole cluster.
- **The same editor could apply a cluster-wide object as YAML** when KubeiQ's own access to the
  cluster allows it. That is the case with an uploaded admin kubeconfig, and not with the changes
  role KubeiQ ships. This needs a project that covers the whole cluster too.

Only 0.4.0 is affected. To see whether it was used, look in Activity for `k8s.drain`, and for
`k8s.create` and `k8s.edit` of cluster-wide kinds.

## 0.4.0 — 2026-12-21

### Upgrading from 0.3.0

Nothing has to be done before the upgrade; database migrations run when the API starts. After
it, check these (details in `docs/user/backup-and-upgrade.md`):

- **Uploaded kubeconfigs can no longer run programs.** A kubeconfig that logs in through `exec`
  or an `auth-provider`, or that points to files, is refused on upload, and those fields are
  removed from stored files when they are used. A cluster saved that way in 0.3.0 loses its
  login: connect it again with the connect command.
- **Watch is on.** KubeiQ scans every cluster in a project every 5 minutes, with rules only. It
  calls no model unless you turn that on. `KUBEIQ_WATCH=false` turns it off.
- **Notifications are new**; nothing is sent until you add a channel. Channels cannot reach
  private network addresses unless `KUBEIQ_ALLOW_PRIVATE_WEBHOOKS=true`.
- **Re-apply the read-only role** (`deploy/rbac/kubeiq-readonly.yaml`, or run the connect
  command again) to give KubeiQ the read rules added since 0.3.0. Old connections keep working
  without it; the features that need the new rules stay empty. Where cluster changes are on,
  re-apply `deploy/rbac/kubeiq-changes.yaml` as well.
- Set a **daily token budget** if you use a paid model (Settings, AI Model).

### Added

- **Watch.** KubeiQ scans every cluster on a schedule (every 5 minutes; Settings, Notifications)
  and keeps a history of what broke, why, since when and how often it came back. Overview shows
  how long each workload has been failing and what was resolved in the last day. Alerts for
  failing workloads are built from these incidents, so the message carries the root cause and
  the fix command. Watch runs without a model; using the model for unexplained incidents is an
  opt-in. `KUBEIQ_WATCH=false` turns the loop off.
- **Detector Pack 2.** With no model, Cluster Doctor now also explains pods that are never
  created (ResourceQuota, LimitRange, a missing ServiceAccount, an admission webhook that is
  down or says no, Pod Security), volume claims that stay Pending and volumes that fail to
  mount, RBAC "forbidden" errors in a crashing app (with the Role and RoleBinding to create),
  Ingresses that route to a missing Service, autoscalers with a missing target, no metrics or
  stuck at their maximum, evictions, DNS failures, Jobs past their deadline, CronJobs that
  cannot start and cert-manager certificates that are not ready or about to expire.
- **Show Evidence.** Every root cause lists the exact events, log lines and object fields it
  rests on, each linked to the object in Cluster Manager.
- **The gate covers 18 broken workloads** (`examples/broken-workloads`): each must get the right
  root cause and a fix command that works, with no model, on a kind cluster. The results are
  published as the Scorecard on the website.
- **Daily token budget** for the model (Settings, AI Model, or `KUBEIQ_LLM_DAILY_TOKENS`). When
  it is reached KubeiQ keeps diagnosing without the model until the next day. Each investigation
  records the tokens it used.
- Investigations that were running when the server restarted start again instead of failing.

- **One health verdict everywhere.** The status bar, Overview, the Cluster Map and alerts count
  failing and degraded workloads the same way, from the detectors Cluster Doctor uses. The
  status bar shows the connection and the workload health as two separate facts; a reachable
  cluster is "Connected", not "Healthy".
- Overview's Needs Attention shows why each workload is failing and what is actually broken
  (for example the Service in front of a Deployment), and reads one small health call per
  cluster instead of the whole Cluster Map.
- Cluster Doctor: the scan header shows the cluster, namespace and time with Re-run; affected
  resources link to Cluster Manager and the Map; history has paging and a cluster filter;
  suggested namespaces to investigate; Stop for Ask KubeiQ answers.
- Cluster Map keeps your zoom and position while it refreshes, puts selection, search and
  Problems Only in the address, and links each object to Cluster Manager and its logs.
- Cluster Manager: keyboard-reachable rows, a resizable details panel, the open tab in the
  address, YAML drafts that survive a tab switch, logs that append instead of reloading, and a
  terminal that keeps its shell when the font size changes.
- Timeline groups repeated events per workload with an activity strip; Pod Distribution tells
  "not scheduled" from "starting" and links each pod.
- Shared dialogs, confirmations, toasts, loading/empty/error states and a visible focus ring
  on every screen; friendly error and not-found pages.
- The assistant keeps its conversation and a running answer when the panel is closed.
- A browser smoke test (Playwright) for the first-run path, run in CI.
- **A calmer sidebar.** Products, Insights and System. Pin up to five items to the top (any resource
  kind too, from Cluster Manager's kind list), or collapse the sidebar to an icon rail; both follow
  you to any browser.
- **Cluster status bar.** The cluster in scope, its health (reachable, readable, nodes Ready),
  version, nodes, namespaces, pods and CPU and memory usage when metrics-server runs. "No access"
  opens its fix; "Degraded" opens Cluster Doctor.
- **Command palette (Ctrl+K).** Jump to any page, resource kind or setting, find objects by name in
  the cluster in scope and open or investigate them, switch clusters, toggle the theme.
- **Ctrl+1 to Ctrl+9** switch clusters. KubeiQ remembers your last cluster per user.
- Breadcrumbs: Cluster Manager / Deployments / checkout.
- **Clusters screen.** One row per cluster with its labels, how it connects, its default namespace,
  when it was added and whether it works, each tested on its own (Test, Test All). Edit a cluster in
  one dialog: General (display name, labels, default namespace, project), Connection (test, replace
  credentials) and Usage (metrics on or off, CPU and memory warning and critical levels that colour
  every usage bar).
- **Labels and environments.** Presets (production, staging, development, ...) and custom labels
  with colours, shown in the cluster switcher. Changes on a production cluster ask for its name.
- **Connect with a token.** API server address, ServiceAccount token and CA, tested before saving.
  TLS is always verified; there is no switch to skip it.

- **Cluster cards on Overview.** Switch between the ledger and a card per cluster, at four sizes
  (Glance, Standard, Detailed, Full): health, nodes, pods, namespaces, CPU, memory and disk bars,
  24-hour trend lines, failing workloads with Investigate, the latest warnings. Filter by label
  (other cards dim), sort by health, name or usage, and open a card into a large view. Your choice
  is saved per user.
- **Usage history** (ADR 0015): KubeiQ records each cluster's usage every minute, keeps a day of
  minutes and a week of 10-minute averages, so trend lines show measured data only. Disk usage comes
  from the kubelet when KubeiQ's identity may read it, and is never guessed.

- **Resource tables that read like kubectl and more.** Pods show their real reason as a coloured
  pill (CrashLoopBackOff, ImagePullBackOff, Init:Error), a dot per container, restarts highlighted,
  CPU and memory against their limits, node and IP; workloads their images and strategy; nodes their
  usage, pods of allocatable and taints. Sort by any column, show, hide and reorder columns (saved per
  user and kind), compact rows, a searchable namespace picker, and click a namespace to filter.
  Failing rows offer Investigate.
- **Live lists.** Tables follow the cluster through Kubernetes watches, batched so a crash-looping pod
  does not flicker, with a Live indicator; big lists render only the rows on screen (5,000 rows).

- **Edit YAML with a diff.** Edit an object, review what the API server would store (a dry run),
  then apply. A few seconds later KubeiQ checks whether something in the cluster set fields back
  (an autoscaler) and says which. Create objects from YAML the same way.
- **Terminal and files.** Open a shell in a container (bash, ash or sh, whichever it has; distroless
  images get the `kubectl debug` command), browse its files and download one. Both need cluster
  changes on and an editor, and every session and download is recorded.
- **A better log viewer.** Live or paused (new lines wait), search with next and previous, wrap,
  timestamps, errors and warnings coloured, copy and download.
- **More actions.** Drain a node (respects disruption budgets, skips DaemonSet pods), run a CronJob
  now, suspend and resume CronJobs and Jobs. Production clusters ask for their name first.

- **Analyze logs with AI.** One click in the log viewer: a summary, the lines that matter (click one
  to jump to it), the root cause, fix steps with complete commands and what to watch next, from
  bounded, redacted logs plus the pod's status and events. Ask follow-up questions in place.
- **Cluster assistant.** The sparkle button in the top bar opens an assistant for the cluster in
  scope: "why is checkout failing", "which pods restarted today". It looks at the cluster live with
  read-only tools it picks itself (each check shows as it runs), stays inside the namespaces you may
  read, and keeps your conversations (rename, delete). It starts with suggestions from the
  cluster's current problems.

- **Timeline.** Everything that happened in a cluster in one live feed: Kubernetes events plus
  KubeiQ's own entries (investigations, changes made in Cluster Manager, terminals, connections).
  Filter by type, source, namespace and text; open an event's details; Explain a warning with the
  assistant.
- **Pod Distribution.** A balance score for how evenly pods spread, pods per node against
  allocatable with the average marked, node cards with usage, pending pods with Investigate, and
  nodes that look safe to remove, with why.
- **Health-first map.** Cluster Map's overview shows failing apps first, then degraded, then healthy.

- **Settings, regrouped.** Areas grouped as Workspace, People, Intelligence, Operations and System.
  New: General (show usage, namespaces in lists, compact rows, typing the name to delete, for the
  whole workspace), Appearance (theme, row density, code font, for you), License (plan, limits and
  usage), a fuller About with Copy diagnostics, and a Danger Zone (clear activity, remove all
  clusters, reset the workspace), each with a typed confirmation and recorded.
- **Users show their status.** Invited until the first sign-in, then the last sign-in time; revoke an
  invitation, send a new password, or copy the sign-in link for Google users.

- **Notifications.** Alerts in Slack, Microsoft Teams, Discord, Telegram, email or a signed webhook,
  each with Send test. Rules: a cluster unreachable (and back), lost read access, a workload failing
  longer than N minutes, a node NotReady, a critical Cluster Doctor finding, warning events with
  chosen reasons, plan limits. One check per cluster per minute feeds every rule; an alert goes out
  once, again after the cooldown, and when resolved, never during quiet hours. Choose per cluster
  which channels and rules apply. Alerts link back to KubeiQ (set `KUBEIQ_APP_URL`).
- **Activity you can search.** Filter by action, user, cluster and text, page through it, and open an
  entry's details; it refreshes by itself.
- Every change endpoint is covered by a test that a viewer cannot use it.

### Changed
- The read-only role reads metrics and the remaining built-in kinds (still no Secrets). Run the
  connect command again on existing clusters to show usage.
- The optional changes role adds what the new actions need (update and create on common kinds,
  pod eviction, pod exec). Apply it again where cluster changes are on.

### Security
- **An uploaded kubeconfig can no longer run a command on the KubeiQ server.** Files that log in
  through a plugin (`exec`, `auth-provider`) or point at files on disk are refused at upload and at
  connect, and those fields are removed before any stored file is used. Use the connect command.
- **Cluster Manager paths cannot leave their namespace.** `.` and `..` are refused in every part
  of a request.
- **The incident chat and AI investigations stay inside the namespaces you may read.**
- **Redaction catches more**: `DB_PASS`, `ENCRYPTION_KEY`, `AccountKey`, Stripe, Google and GitLab
  keys, quoted and multi-word values, and long random strings with no name. Every message is
  redacted once more just before it goes to the model. Event and container status messages are
  redacted too. Names of Secrets and ConfigMaps are no longer masked: a diagnosis needs them.
- Refused cluster changes are recorded in Activity, like the ones that went through.
- Notification webhooks cannot reach loopback or cloud metadata addresses, or private networks
  unless `KUBEIQ_ALLOW_PRIVATE_WEBHOOKS=true`, and do not follow redirects.
- Next.js 16.4.6, LiteLLM 1.114 and four other packages, for published advisories.

### Fixed
- One malformed AI reply no longer fails a whole scan: that issue keeps its rule-based result.
- Alerts survive a restart: nothing is sent twice and "Resolved" is not lost. A cluster KubeiQ
  cannot reach no longer marks its workload alerts as resolved.
- The plan-limit alert is sent once, not on every reminder.
- Sign-in with an email longer than 64 characters failed on Postgres.
- The Files tab works on production clusters: it asks for the cluster name once per session.
- Three more failures are explained without an AI model: a hostname that points at a Service that
  does not exist, a crash with an error KubeiQ has no rule for (the line the app died on is
  quoted, and the ConfigMap it reads is named), and a failed Job (with a command to run it again).

## 0.3.0 — 2026-10-30

### Added
- **Ask about an issue.** Every diagnosed issue in Cluster Doctor has a follow-up chat: ask why
  it started, what else it affects or how to check the fix. Answers use the diagnosis and look
  at the live cluster (logs, events, pods) with read-only access, showing each check as it runs.
  Questions and answers stay on the investigation, so the team sees the same thread.
- **Connect a cluster with one command** (ADR 0014). Settings › Clusters shows a command with a
  one-time code; run it where kubectl works and the cluster appears in KubeiQ, in your project,
  by itself. KubeiQ tests the cluster before saving it and says why when it cannot reach it.
- **minikube and kind on the same machine just work.** The connect command and the installer link
  KubeiQ to the cluster's Docker network.
- **Every cluster in one place.** Settings › Clusters puts each cluster in your project with one
  switch, and new clusters join it by themselves (the command, a pasted file, GKE). Contexts of the
  server's kubeconfig can be hidden, and those that log in through gcloud, aws or az get a Fix: one
  command gives KubeiQ its own read-only access, and the new cluster takes the old one's place.
- **Uninstall** with one command (`deploy/uninstall.sh`): removes KubeiQ's containers, data,
  images and install directory, and nothing else. `--keep-data` keeps it to come back later.
- **GKE: Check Access** lists a project's clusters before you add it and shows, per cluster, the
  exact commands for any missing access.

### Changed
- Cluster Manager shows an icon for every kind, and side menus use a bolder weight.
- The top bar opens on a cluster that works, lists working clusters first and says which ones
  need a fix. Overview links broken clusters to Settings and tells admins about connected clusters
  that are in no project.
- Cluster health also checks that KubeiQ may read the cluster, and unreachable clusters say why
  (no answer, refused, unknown host, certificate) with the address.
- KubeiQ serves `connect.sh` itself, so the script always matches the server.

### Fixed
- Logs of a Service in Cluster Manager failed with "Request failed (422)". Validation errors now
  show their message instead of the status code.
- "No contexts in this file" no longer shows while KubeiQ is still checking the clusters.
- A Google Cloud VM without a service account gets one plain sentence instead of Google's error
  page, and the project ID is filled into every command.
- The installer stopped with "the input device is not a TTY" on some Docker Compose versions
  when run as `curl ... | sh`, before starting KubeiQ.

## 0.2.0 — 2026-10-25

### Added
- **Projects hold the clusters.** KubeiQ works with the clusters in a project, for admins too.
  The first admin sign-in opens a welcome setup: create a project, then add its clusters
  (ADR 0012).
- **Free plan: 3 users, 1 project, 3 clusters.** Settings › Projects shows the usage. Installs
  already over a limit keep working; only adding more is refused.
- **Invite only.** Admins allow people by email under Settings › Users, as Admin, Editor or
  Viewer; editors and viewers join the project at once. Nobody else can sign in.
- **Sign in with Google** (free, ADR 0013), with your own OAuth client in Settings › Sign-In.
  Allowed people sign in with their Google account, without a password.
- **Connect any cluster with read-only access**: `deploy/connect.sh` creates a service account
  for KubeiQ (no access to Secrets) and prints its kubeconfig, for GKE, EKS, AKS and any other
  cluster (ADR 0011).
- **GKE through the server's Google identity**: add project IDs and KubeiQ finds their clusters,
  with short-lived tokens and no stored key. Settings guides the service account setup.
- **Logs on workloads and Services** in Cluster Manager: pick one of their pods, the ones with
  problems first.

### Changed
- Settings › Clusters shows everything connected and two ways to add a cluster: Kubeconfig or
  Google Cloud.
- The API runs as the user who installed KubeiQ, so it can read that user's `~/.kube/config`
  on Linux. A kubeconfig it cannot read is reported instead of failing the cluster list.
- `KUBEIQ_CORS_ORIGINS` also accepts a comma-separated list.

### Upgrading from 0.1.0
Run the installer again. It sets the user the API runs as and pulls the 0.2.0 images; the
database is migrated on start. On the next admin sign-in, create a project and add your
clusters: until then, KubeiQ shows no clusters. Nothing is deleted.

## 0.1.0 — 2026-10-24

First release: Cluster Doctor, Cluster Map and Cluster Manager in one self-hosted install, with
a one-origin proxy, automatic HTTPS for a domain, Postgres, generated secrets and published
images (ADR 0010).
