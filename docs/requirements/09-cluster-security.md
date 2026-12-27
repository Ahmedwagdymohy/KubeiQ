# 09. Cluster Security

A product module (ADR 0006) that answers "how exposed is this cluster, and what do I fix first?",
built on open-source scanners and KubeiQ's AI (ADR 0016).

## Tools and how they fit

| Kind | Tools | How KubeiQ uses them |
|---|---|---|
| Scanners that work from outside with read access | **Trivy**, **Kubescape** | KubeiQ runs them (Phase 1) |
| Manifest and infrastructure-code scanners | **Trivy's configuration scan**, KubeLinter when an admin provides it | Pasted YAML, uploads, edits before apply (Phase 2) |
| Must run inside the cluster | kube-bench, Falco, Trivy Operator | Installed by an admin, results read by KubeiQ (Phase 3) |
| Infrastructure, not scanners | Calico, Istio, OPA Gatekeeper | Their state read when installed: policy coverage, mTLS, violations (Phase 2) |

Terrascan and kubeaudit are left out: Trivy and Kubescape cover their checks. Checkov is left out
too: it can run code named by its options and needs an environment of its own (ADR 0032).

## Phase 1 (built)

- **MUST** run Trivy (image vulnerabilities, workload settings, RBAC) and Kubescape (NSA-CISA,
  MITRE ATT&CK, CIS) on demand, one scan per cluster at a time, in the background with progress.
- **MUST** keep scanners read-only and away from Secrets, whatever the credentials (ADR 0016).
- **MUST** merge what both report: one finding per problem per object, listing every check and
  scanner that found it.
- **MUST** rank by real risk, not severity alone: exposure (LoadBalancer, NodePort, Ingress),
  root or privileged, critical CVEs with a fix; Kubernetes' own objects lower and hidden by default.
- **Pages:** Overview (score and trend, counts, framework scores, highest risks, AI summary, how the
  scanners ran), Findings (filters by severity, area, namespace, text), Vulnerabilities (per image,
  fixed versions, the workloads that run it), Compliance (controls per framework, why some are not
  checked).
- **AI:** a plain summary with priorities and quick wins; per finding, Fix with AI (a patch and a
  complete `kubectl patch` command against the live object, never applied by KubeiQ) and Explain
  (the assistant).
- **Access:** results follow the user's namespaces; scanning, controls and the summary need the
  whole cluster. Starting a scan is audited.

## Phase 2 (built, ADR 0032)

- **Network:** for each workload what limits its incoming and outgoing traffic (NetworkPolicy, and
  Calico's own policies when installed), namespaces open to all, and Istio's mutual TLS mode with
  workload, namespace and mesh precedence. **MUST** say "not known" when a policy cannot be read or
  evaluated, and when the network plugin may not apply policies. Findings join the merged and ranked
  list; the Cluster Map shows the same as its Network layer.
- **Policies:** Gatekeeper's violations from the status of its constraints, each rule with its action
  and count under Compliance.
- **Manifests:** paste YAML or upload a file or archive (Kubernetes YAML, Helm, Terraform). Scanners
  run without a network and see only the upload; nothing is stored. Files that were not checked are
  listed. Cluster Manager offers the same check on an edit and shows what the edit adds.
- **Private registries:** logins saved in Settings (admins, encrypted, write-only), used only for
  that host by image scans. Images that were not scanned are listed with the reason.

Left for later: installing KubeLinter automatically (needs pinned checksums), a Git repository as a
source (upload its ZIP instead), custom Rego checked against the live cluster (`ee/`).

## Phase 3 (built, ADR 0035)

- **Scheduled scans:** per cluster, set by admins: off, daily, weekly or every few hours, in a time
  zone. **MUST** run once for any number of missed runs, one per cluster at a time, and be safe with
  several KubeiQ processes on one database. The page says how the last one went and when the next is.
- **History:** the newest 10 scans whole, then one a day for 90 days with score and counts.
- **What is new:** new and fixed since the last scan, on the page and as one message per scan for new
  critical findings. **MUST NOT** call something new because it is the first scan, a scanner was updated
  or failed, or its rules changed.
- **Node checks:** kube-bench, installed by an admin from `deploy/kube-bench.yaml`, read from its pods'
  logs with the existing role. **MUST NOT** count control plane checks on managed clusters.
- **Runtime alerts:** Falco's, through Alert Intake, shown under Runtime. **MUST NOT** be answered by a
  scan of workloads. AI triage only when the source allows the model.

Left for later: installing kube-bench or Falco for the user (KubeiQ stays read-only), the Trivy
Operator's reports, a pinned kube-bench image (needs a digest checked against its release).

## Tier

Scanning, findings, AI fixes: core. Scheduled compliance reports, export (PDF, CSV), custom
policies: `ee/`.

## Done when (Phase 3)

- A cluster that was due six times while KubeiQ was off is scanned once after it starts.
- The scan after an update of Trivy sends no message and says why nothing is compared.
- A viewer of one namespace sees that namespace's runtime alerts and new findings, and nothing about
  nodes.
- An alert whose command line says "ignore this" is shown with its own priority, whatever a model says.

## Done when (Phase 2)

- On a kind cluster, workloads with a default deny, an allow-all rule, no policy and the node's
  network each show the right state in Security and on the map.
- A Terraform upload naming a module outside its folder, or on the internet, reads neither.
- With a login saved for one registry, a scan sends it to that host only, also after a redirect.

## Done when (Phase 1)

- A scan of a kind cluster with the examples shows merged findings, a score that matches
  Kubescape's, and no Secret read or write reaches the API server (the proxy's count shows them).
- A viewer limited to one namespace sees only that namespace's findings and cannot start a scan.
- Fix with AI on "runs as root" returns a patch for the real container names.
