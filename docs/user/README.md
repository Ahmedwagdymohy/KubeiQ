# KubeiQ User Guide

How to install, connect and run KubeiQ. Each page is one task: what it is, the steps, what to
expect and what can go wrong. Names in **bold** are the labels you see in the app.

## Start Here

| Page | What it covers |
|------|----------------|
| [Install](install.md) | Requirements, the one-line installer, Docker Compose by hand, first sign-in, HTTPS, pinning a version, uninstall |
| [Install on Kubernetes](helm.md) | The Helm chart: ingress or Gateway, your own Postgres, backup, upgrade, uninstall |
| [Connect Clusters](connect-clusters.md) | The connect command, kubeconfig files, GKE, EKS and AKS through the cloud identity, minikube and kind, the read-only role, projects and plan limits |
| [AI Model](ai-model.md) | Running without a model, adding connections, choosing which model does what, what is sent and what is masked, budgets and what it costs |

## Run It

| Page | What it covers |
|------|----------------|
| [Watch and Alerts](watch-and-alerts.md) | Scheduled scans, incidents, channels, alert rules, cooldown, quiet hours, alerts per cluster |
| [Verified Environments](verified-environments.md) | Where KubeiQ has actually run, with date and version, and what has not been tried yet |
| [Chat Bot](chat-bot.md) | `/kubeiq diagnose` in Slack and Microsoft Teams: setup, what a channel may see, questions in the thread |
| [Moving from Opsgenie](migrate-from-opsgenie.md) | Keep alerts arriving in KubeiQ from Jira Service Management, incident.io, Rootly, PagerDuty or Better Stack |
| [Command Line and kubectl Plugin](cli.md) | `kubeiq diagnose` in a terminal or a pipeline, the kubectl plugin, and `kubeiq local` to try KubeiQ on your machine |
| [Upgrade Advisor](upgrade-advisor.md) | What the next Kubernetes version breaks: old API versions, add-ons, node versions, support dates and cost |
| [Metrics](metrics.md) | Connecting Prometheus, Thanos, Mimir or VictoriaMetrics: what Cluster Doctor checks with it, history charts, the access it needs |
| [Alert Intake](alert-intake.md) | Investigating alerts from Alertmanager, Grafana, PagerDuty, incident.io, Rootly, Jira Service Management, Better Stack and Opsgenie: setup, matching labels, grouping, limits |
| [Log Sources](log-sources.md) | Earlier logs from Loki, Elasticsearch or OpenSearch: adding a source, labels and fields, what a diagnosis reads, the range in a pod's logs |
| [Incident Reports](incident-reports.md) | Sharing an investigation or one issue: a Slack message, a Markdown post-mortem, a PDF, a public link |
| [Users and Projects](users-and-projects.md) | The master key admin, users, viewer, editor and custom roles, two-factor sign-in, projects, the free plan, license keys |
| [Sign In with Google](google-sign-in.md) | The OAuth client, the redirect URI, allowing people by email |
| [Company Sign-In](company-sign-in.md) | OpenID Connect in every plan, with people allowed by email. SAML, LDAP, and groups that decide roles with Pro |
| [GitOps and Git](gitops.md) | What Argo CD and Flux deliver, the commit behind an incident, connecting GitHub or GitLab, opening a fix as a pull request |
| [Cluster Changes](cluster-changes.md) | The admin switch, the changes role, applying a fix from Cluster Doctor, confirmations, production clusters, the terminal and files |
| [Automatic Fixes](automatic-fixes.md) | Letting KubeiQ apply the fixes its rules know exactly: what can run, the switches per project, approvals, limits, and what is put back |
| [Policy Management](policy-management.md) | See the cluster's admission policies, what breaks them and open exceptions; draft new policies |
| [Compliance Evidence Packs](compliance-evidence.md) | What KubeiQ records, sorted by NIS2, DORA and CRA requirements, as a file for an auditor (Enterprise) |
| [Activity Log](activity-log.md) | What is recorded, exporting it, how long it is kept, sending each event to your own collector |
| [Fleet](fleet.md) | Every cluster at once: the inventory with add-ons and versions, search by name, and how a namespace differs between two clusters |
| [KubeiQ Cloud](kubeiq-cloud.md) | The hosted KubeiQ: what differs from your own server, connecting with the Agent, public addresses only, who holds the master key |
| [Overview, Map and Tables](map-and-manager.md) | Arranging the Overview, grouping the Cluster Map, large clusters, columns, views for cert-manager, KEDA, Karpenter, Gateway API and Argo Rollouts, the namespace overview, Helm releases, port-forward |
| [Runbooks](runbooks.md) | Your team's own steps beside a diagnosis: adding one, what it is shown for, what the AI model does with it |
| [Cluster Security](cluster-security.md) | Scans and findings, network coverage, Gatekeeper, checking manifests before they are applied, private image registries |
| [Cluster Cost](cluster-cost.md) | Preview. What a cluster costs, idle cost, your own prices, the price table |
| [Headlamp Plugin](headlamp-plugin.md) | KubeiQ's diagnosis inside Headlamp: install, the token, matching clusters, allowed origins |
| [API Tokens and MCP](mcp.md) | Personal tokens, signing in from Claude Code, Cursor and other AI tools, what they can read, proposed changes, the context file |
| [MCP Sources](mcp-sources.md) | Let investigations read from monitoring, tickets and other systems through their MCP servers, with a list of allowed tools |
| [Backup and Upgrade](backup-and-upgrade.md) | What to back up, how to upgrade, and what each version changes |

## When Something Is Wrong

| Page | What it covers |
|------|----------------|
| [Troubleshooting](troubleshooting.md) | Unreachable and No access, missing usage numbers, model errors, alerts that do not arrive, a lost master key, logs |
| [What Cluster Doctor Finds Without a Model](reference-detectors.md) | Every failure the rules recognise and the fix each one offers |
| [Scoreboard](scoreboard.md) | How often KubeiQ finds the root cause, with and without a model, and how to run it with your own model |

## Related

- [`SECURITY.md`](../../SECURITY.md): the security model and how to report a vulnerability
- [`CHANGELOG.md`](../../CHANGELOG.md): what changed in each version
- [`examples/broken-workloads`](../../examples/broken-workloads/README.md): broken workloads to
  try KubeiQ on, and the test that gates each release
- [Architecture](../architecture.md) and the [decision records](../adr/README.md), for how it is
  built
