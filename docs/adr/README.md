# Architecture Decision Records

Short records of significant decisions. To change a decision, add a new ADR that supersedes the old one.

| # | Title | Status |
|---|-------|--------|
| [0001](0001-open-core-licensing.md) | Open-core licensing | Accepted |
| [0002](0002-self-hosted-data-layer.md) | Self-hosted data layer (no BaaS) | Accepted |
| [0003](0003-kubernetes-client-and-cluster-source.md) | Kubernetes Python client + ClusterSource | Accepted |
| [0004](0004-litellm-provider-agnostic-llm.md) | LiteLLM for provider-agnostic LLM access | Accepted |
| [0005](0005-hybrid-diagnosis-async-investigations.md) | Hybrid diagnosis and async investigations | Accepted |
| [0006](0006-one-platform-products-as-modules.md) | One platform, products as modules | Accepted |
| [0007](0007-cluster-map-built-on-headlamp-logic.md) | Cluster Map built on Headlamp's map logic | Accepted |
| [0008](0008-users-master-key-and-projects.md) | Users, master key sign-in and project-scoped access | Accepted, limits superseded by 0038 |
| [0009](0009-opt-in-cluster-changes.md) | Cluster changes are opt-in, confirmed and audited | Accepted |
| [0010](0010-production-deployment.md) | Production deployment: one entry point, Postgres, published images | Accepted |
| [0011](0011-connecting-clusters.md) | Connecting clusters: read-only service accounts and cloud identity | Accepted |
| [0012](0012-projects-hold-clusters.md) | Projects hold the clusters; first sign-in sets one up | Accepted, limits superseded by 0038 |
| [0013](0013-sign-in-with-google.md) | Sign in with Google in the free core | Accepted |
| [0014](0014-one-command-connect.md) | Connecting a cluster with one command | Accepted |
| [0015](0015-usage-history.md) | Usage history for trend lines: measured samples in our own database | Accepted |
| [0016](0016-security-scanners.md) | Cluster Security: pinned scanners behind a read-only proxy | Accepted |
| [0017](0017-kubeiq-agent.md) | The KubeiQ Agent: an outbound tunnel for private clusters | Accepted |
| [0018](0018-api-tokens-and-mcp.md) | Personal API tokens and a read-only MCP server | Accepted |
| [0019](0019-change-journal.md) | What Changed: cluster memory plus a change journal without values | Accepted |
| [0020](0020-license-keys.md) | Offline license keys and the extension point for ee/ | Accepted |
| [0021](0021-shared-relations.md) | Relations between objects are shared platform code | Accepted |
| [0022](0022-two-factor-sign-in.md) | Two-factor sign-in with authenticator and backup codes | Accepted |
| [0023](0023-apply-fix.md) | Apply Fix: reviewed, checked and reversible fixes from the rules | Accepted |
| [0024](0024-alert-intake.md) | Alert Intake: other tools' alerts start one bounded, focused investigation | Accepted |
| [0025](0025-team-memory.md) | Team Memory: what ended an incident, told the next time to whoever may know | Accepted |
| [0026](0026-ai-providers-and-routing.md) | Several AI connections, the model picked by kind of task, budgets in tokens or money | Accepted |
| [0027](0027-eks-and-aks-through-the-machines-identity.md) | EKS and AKS through the machine's identity | Accepted |
| [0029](0029-public-report-links.md) | Public links to a cleaned copy of an incident report | Accepted |
| [0030](0030-registry-tag-lookup.md) | Registry tag lookup: a suggestion from a public registry | Accepted |
| [0031](0031-company-sign-in.md) | Company sign-in with OpenID Connect, SAML and LDAP | Accepted |
| [0032](0032-security-phase-2.md) | Cluster Security phase 2: network coverage, manifest checks, private registries | Accepted |
| [0033](0033-activity-outside-kubeiq.md) | Activity outside KubeiQ: export, retention and live stream | Accepted |
| [0034](0034-helm-releases-and-port-forward.md) | Helm releases from metadata, and port-forward as a command | Accepted |
| [0035](0035-security-phase-3.md) | Cluster Security phase 3: scheduled scans, node checks, runtime alerts | Accepted |
| [0036](0036-permissions-and-custom-roles.md) | Permissions as verbs, and custom roles | Accepted |
| [0037](0037-product-flags.md) | Turning products on and off | Accepted |
| [0038](0038-free-plan-limits.md) | The free plan: no user limit, 1 project, 5 clusters | Accepted |
| [0039](0039-sign-in-tiers.md) | One OpenID Connect provider is free; SAML, LDAP and groups are Pro | Accepted |
| [0040](0040-agent-context-and-untrusted-text.md) | The model gets the neighbourhood first, and reads cluster text as data | Accepted |
| [0041](0041-public-scoreboard.md) | A public scoreboard: numbers come from runs, graded by fixed patterns | Accepted |
| [0042](0042-prometheus-metrics-as-evidence.md) | Prometheus-compatible metrics are evidence, read through one small source | Accepted |
| [0043](0043-verified-environments.md) | Verified environments come from recorded runs | Accepted |
| [0044](0044-upgrade-advisor.md) | Upgrade Advisor: a read-only product that says what the next Kubernetes version breaks | Accepted |
| [0045](0045-cli-kubectl-plugin-and-local-mode.md) | One small binary: the CLI, the kubectl plugin and local mode | Accepted |
| [0046](0046-alert-grouping-and-more-intakes.md) | Alert storms are one investigation; five more intakes | Accepted |
| [0047](0047-chat-bot-and-approvals-interface.md) | Chat bot for Slack and Teams, and the interface for approving in chat | Accepted |
| [0050](0050-gitops-awareness.md) | GitOps awareness: reading Argo CD and Flux | Accepted |
| [0051](0051-git-connections-and-fix-as-pull-request.md) | Git connections, the commit behind a change, and fixes as pull requests | Accepted |
| [0052](0052-deployment-verification.md) | Deployment verification | Accepted |
| [0053](0053-fleet-search-inventory-compare.md) | Fleet: search, inventory and compare across clusters | Accepted |
| [0054](0054-mcp-server-v2.md) | MCP server v2: more to read, proposals a person approves, sign-in from the tool | Accepted |
| [0055](0055-mcp-client.md) | MCP sources: the agent reads from other systems, through tools an admin allowed | Accepted |
| [0056](0056-log-sources.md) | Log sources: history from Loki, Elasticsearch and OpenSearch | Accepted |
| [0057](0057-security-quick-wins.md) | Accepted risks that expire, fixes that close many results, and reading reports already in the cluster | Accepted |
| [0058](0058-curated-crd-views-runbooks-detector-packs.md) | Views for popular add-ons, the team's runbooks, and detector packs without code | Accepted |
| [0059](0059-headlamp-plugin.md) | A Headlamp plugin that reads from KubeiQ | Accepted |
| [0060](0060-cluster-cost.md) | Cluster Cost: a module that prices a cluster from what Kubernetes already says | Accepted |
| [0061](0061-opencost.md) | An OpenCost in the cluster is read for its prices, never required | Accepted |
| [0062](0062-waste-and-right-sizing.md) | Waste detectors and right-sizing: fixed rules, with the evidence shown | Accepted |
| [0063](0063-apply-right-sizing.md) | Applying right-sizing: a reviewed change, watched, taken back when it goes wrong | Accepted |
| [0064](0064-cost-budgets-and-alerts.md) | Cost budgets, anomalies and a weekly digest, through the existing notifications | Accepted |
| [0065](0065-sleep-schedules.md) | Sleep schedules: namespaces that are not production scale to zero outside their hours | Accepted |
| [0066](0066-gpu-view-and-autoscaler-advisor.md) | GPUs and the autoscaler advisor: read, explain, change nothing | Accepted |
| [0070](0070-automatic-fixes.md) | Automatic fixes from an allowlist: rules only, per project, checked and put back | Accepted |
| [0071](0071-runtime-aware-ranking.md) | Runtime-aware ranking from Kubescape's node agent, with no sensor of KubeiQ's own | Accepted |
| [0072](0072-pinned-and-signed-engines.md) | Embedded engines pinned by digest, signatures verified when pinned | Accepted |
| [0073](0073-supply-chain.md) | Supply chain tab: signatures against named signers, SBOMs on request, VEX that never hides | Accepted |
| [0074](0074-policy-management.md) | Policy Management reads Kyverno, Gatekeeper and ValidatingAdmissionPolicy; drafts CEL policies, applies none | Accepted |
| [0075](0075-compliance-evidence-packs.md) | Compliance evidence packs (Enterprise): a mapping to evidence for NIS2, DORA and the CRA, never a verdict | Accepted |
| [0076](0076-ai-workload-posture.md) | AI workload posture: agents, MCP servers and model servers, and what each could reach | Accepted |
| [0077](0077-agent-audit-and-identity.md) | Agent audit and identity (Enterprise): every tool call recorded with who made it, also as OpenTelemetry | Accepted |
| [0080](0080-plan-matrix.md) | One list says which plan has what; Pro at $30 a month per install | Accepted |
| [0081](0081-selling-paid-plans.md) | Selling paid plans: own keys, a merchant of record, issued by hand at first | Accepted; checkout proposed |
| [0085](0085-kubeiq-cloud-one-instance-per-customer.md) | KubeiQ Cloud: one KubeiQ per customer, and hosted mode | Accepted |
| [0090](0090-website-buying-path.md) | The website's buying path is configured when the site is built | Accepted |
| [0091](0091-console-look.md) | The app looks and works like a cloud console; the menu is grouped by task | Accepted |
