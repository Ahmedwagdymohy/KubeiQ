# Metrics

Connect a cluster's Prometheus and KubeiQ uses it as evidence. It works with Prometheus, Thanos,
Mimir, VictoriaMetrics, Grafana Cloud and anything else that answers the Prometheus HTTP API.

It is optional. Without it everything else works as before.

## What You Get

- **CPU throttling.** A container held back by its CPU limit is reported with the share of time it
  was throttled and a command that raises the limit.
- **Memory before a kill.** An OOM-killed container says whether memory climbed steadily (a leak:
  a higher limit only delays it) or jumped at start (the limit is too small).
- **Errors after a rollout.** When 5xx answers rise after a new version rolls out, Cluster Doctor
  points at the rollout. It reads Istio and ingress-nginx request counters.
- **History in Cluster Manager.** Pods and workloads get a History tab: CPU, memory, throttling,
  restarts and network errors, from 1 hour to 30 days.
- **Questions about time.** With an AI model connected, it can read a workload's history during an
  investigation: when something started, whether memory grows.

Every finding from metrics shows the query behind it, so you can run it yourself.

## Connect

Open **Settings › Clusters**, edit the cluster, and open **Metrics**. Only admins can.

### A Service in the Cluster

KubeiQ lists the Services that look like Prometheus. Pick one, or type the namespace, Service and
port. Press **Test**, then **Save Metrics**.

KubeiQ reads it through the cluster's own connection, so nothing new is exposed. The account KubeiQ
uses must be allowed to reach that one Service. Apply this, with your own names:

```yaml
apiVersion: rbac.authorization.k8s.io/v1
kind: Role
metadata:
  name: kubeiq-metrics
  namespace: monitoring
rules:
  - apiGroups: [""]
    resources: ["services/proxy"]
    resourceNames: ["prometheus-operated:9090", "http:prometheus-operated:9090"]
    verbs: ["get"]
---
apiVersion: rbac.authorization.k8s.io/v1
kind: RoleBinding
metadata:
  name: kubeiq-metrics
  namespace: monitoring
roleRef:
  apiGroup: rbac.authorization.k8s.io
  kind: Role
  name: kubeiq-metrics
subjects:
  - kind: ServiceAccount
    name: kubeiq-readonly
    namespace: kubeiq
```

The subject is the account that connects the cluster: `kubeiq-readonly` in `kubeiq` for
`connect.sh`, the Agent's account for an Agent, the release's account for the Helm chart. If the
test says KubeiQ is not allowed, this rule is what is missing.

### An Address

For a hosted or shared endpoint. Enter the address without `/api/v1`. For Grafana Cloud or Mimir,
keep the path they give you (for example `/api/prom`). Choose a token or a user and password if
the endpoint needs one. The secret is encrypted and never shown again.

KubeiQ must be able to reach the address from where it runs. A Prometheus that only answers inside
the cluster needs the Service way.

## The Test

**Test** counts the endpoint's targets and looks for what the checks need:

| Not found | What is skipped |
|---|---|
| Container CPU and memory | History charts and the memory check |
| CPU throttling | The throttling check. Some managed services drop these counters |
| kube-state-metrics | The restarts chart |

## Limits

- KubeiQ only reads. It calls the two query endpoints and nothing else.
- An answer is cut to 50 series and 240 points per series. Long ranges use a wider step.
- Metrics are extra evidence. If the endpoint is slow or down, the scan goes on without it. One
  read has 15 seconds for the whole answer.
- The Services KubeiQ suggests are those that look like Prometheus, from the usual namespaces first,
  50 at most. On a cluster with many look-alikes yours may not be among them: type its namespace and
  name instead.
- People limited to some namespaces see history for those namespaces only.

## Without Prometheus

KubeiQ keeps its own history of each cluster's CPU and memory for 30 days, from metrics-server.
It covers the cluster as a whole, not single workloads.

## Not Tried on the Real Thing

Checked against Prometheus running in a test cluster. Thanos, Mimir, VictoriaMetrics and Grafana
Cloud use the same API and should behave the same; they were not run here.
