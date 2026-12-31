# Verified Environments

Where KubeiQ has actually run, with the date and the version. An environment is in the first table only
when a recorded run says so: the table is generated from the files in
[`docs/verified`](../verified), which [`deploy/verify/record.sh`](../../deploy/verify/record.sh) writes.
Nobody types a row in.

Everything else is in the second table, said plainly: not tried yet. Passing tests against a stand-in is
not the same as running on the real thing, and this page does not count it.

## Verified

<!-- verified:start -->
| Environment | Kubernetes | Connected by | Also running there | What worked | KubeiQ | Date |
|---|---|---|---|---|---|---|
| kind on Docker (the development branch, not a release) | kind v1.37.0, 1 node | kubeconfig | kindnet | connects and reads, Upgrade Advisor, investigation | 0.6.0 | 2026-12-31 |
<!-- verified:end -->

What the columns mean:

- **Connects and reads**: KubeiQ reached the cluster and could list what it needs.
- **Investigation**: Cluster Doctor scanned a namespace there and finished.
- **Upgrade Advisor**: the report was produced for that cluster.
- **Also running there**: what the script found in the cluster (network plugin, mesh, policy engine,
  Falco, the KubeiQ Agent). It says KubeiQ ran next to them, not that every feature about them was tried.

## Not Tried on the Real Thing Yet

These pass their tests against stand-ins. None has a recorded run.

| Area | What has not been tried | What it takes |
|---|---|---|
| KubeiQ Agent | A private GKE, EKS or AKS cluster; a cluster behind a company proxy | A small account on each cloud |
| Cloud sign-in | EKS and AKS through the machine's cloud identity, on a real account | AWS and Azure accounts |
| Helm chart | GKE, EKS, AKS; Ingress and Gateway API routes; images built from a branch | The same accounts. On kind the chart was installed and tried by hand, without a record here |
| Alert Intake | Real deliveries from Alertmanager, Grafana Alerting, PagerDuty, Opsgenie, Jira Service Management, incident.io, Rootly and Better Stack | A trial account of each. Alertmanager and Grafana need only a cluster |
| Runtime alerts | Falco with falcosidekick on a real cluster | A cluster with Falco installed |
| Sign-in | Entra ID, Okta and Keycloak (OIDC); SAML and LDAP against a real directory | A tenant of each. Keycloak can run locally |
| Network coverage | Clusters with Calico, Cilium, Istio or Gatekeeper | A cluster with each installed. kind can run Calico and Cilium |
| Metrics | Thanos, Mimir, VictoriaMetrics, Grafana Cloud; a metrics address outside the cluster | An endpoint of each. Prometheus in a cluster was tried by hand, without a record here |
| Upgrade Advisor | EKS, GKE and AKS support dates on a real cluster; a cluster that still has old API writers | Cloud accounts; an old cluster |
| Chat Bot | A real Slack workspace and a real Teams team | A workspace and a team |
| Command line | `kubeiq local` with a local Docker; the Windows builds; Homebrew and krew installs | A machine with Docker; the tap and the krew entry published |

If you run KubeiQ on one of these, a record is welcome: see below, and open a pull request with the file.

## Add a Record

You need `kubectl`, `curl` and `python3`, a KubeiQ that has the cluster connected, and an API token of it.

```bash
export KUBEIQ_TOKEN=...   # an API token: Settings › API Tokens

deploy/verify/record.sh \
  --kubeconfig ~/.kube/config --context my-cluster \
  --cluster "<the cluster's ID in KubeiQ>" \
  --url https://kubeiq.example.com \
  --name "EKS, private endpoint, through the Agent" \
  --namespace default

python3 deploy/verify/build.py
```

The script only reads. It names the kubeconfig and the context it uses, never the current one, and stops
when the cluster it describes is not the one KubeiQ scanned (the Kubernetes versions must match). The token
is not written to the record.

The record holds: the provider and Kubernetes version, the number of nodes, how KubeiQ is connected, what
else runs in the cluster, which checks passed, the KubeiQ version and the date. Give the environment a name
that says what is special about it.

`kubeiq clusters` or **Settings › Clusters** shows a cluster's ID.
