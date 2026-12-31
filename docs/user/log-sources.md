# Log Sources

Kubernetes keeps little of what a container wrote: the current run, one run before it, and nothing of
a pod that is gone. If you keep logs in **Loki**, **Elasticsearch** or **OpenSearch**, connect it and
KubeiQ reads the earlier lines from there:

- **Cluster Doctor** quotes the line a container died on when the node no longer has it, and explains a
  failed Job whose pods were already removed. It works with or without an AI model.
- **Cluster Manager** gets a range in a pod's **Logs** tab: the last hour, 6 hours, 24 hours or 7 days.

KubeiQ asks the store over the network and only reads. It is in the free core. An admin sets it up
under **Settings › Log Sources**.

## Add a Source

1. Select **Add Source** and pick the kind.
2. Enter a **Name** and the **Address**, for example `http://loki.internal:3100` or
   `https://es.example.com:9200`. An address inside your network is fine. A path is kept, so
   `https://gateway.example.com/loki` works.
3. Choose how to **Sign in**: none, a username and password, or a token.
4. Choose the **Clusters** it holds logs of, or leave **Every cluster**.
5. Select **Test**, then **Add Source**.

| Field | For | What to enter |
|-------|-----|---------------|
| Tenant ID | Loki with tenants | Sent as `X-Scope-OrgID` |
| Index | Elasticsearch, OpenSearch | An index or pattern, such as `logstash-*` or `logs-app-*,logs-web-*` |
| CA certificate | HTTPS with a private certificate authority | The CA's certificate in PEM form. There is no switch to skip the check |
| Cluster label and value | A store that holds several clusters | The label that tells them apart and its value for this cluster, for example `cluster` and `prod`. Add one source per cluster |

The password or token is encrypted and never shown again. Changing the address or the way to sign in
asks for it again.

## How Pods Are Named in the Store

KubeiQ filters by namespace, pod and container. The names of those labels or fields differ between
installs, so they can be changed under **Labels** (Loki) or **Fields** (Elasticsearch, OpenSearch).

| Kind | Namespace | Pod | Container | Time | Line |
|------|-----------|-----|-----------|------|------|
| Loki | `namespace` | `pod` | `container` | | |
| Elasticsearch, OpenSearch | `kubernetes.namespace_name` | `kubernetes.pod_name` | `kubernetes.container_name` | `@timestamp` | `message`, else `log` |

These are what Promtail, Grafana Alloy, Fluent Bit and Fluentd write with their Kubernetes settings.
Filebeat writes `kubernetes.namespace`, `kubernetes.pod.name` and `kubernetes.container.name`.
**Test** tells you when a name does not exist, and lists the ones that do.

## What KubeiQ Reads, and When

| Where | When | What |
|-------|------|------|
| Cluster Doctor | A container restarted and the node no longer has the run before | The last 200 lines of the hour before the restart |
| Cluster Doctor | A Job failed and its pods are gone | The last 200 lines of its newest pod, from the 6 hours before the scan |
| A pod's Logs tab | You choose a range | Up to 2,000 lines, the newest of the range |

When a range holds more lines than fit, you get the newest stretch that is complete. That can be fewer
lines than the limit: KubeiQ does not show a log with lines missing in between.

In a diagnosis the proof says where a line came from: "before the last restart, from Loki 'prod'", or
"a pod that is gone, from Loki 'prod'".
When the node still has the earlier run, KubeiQ uses that and does not ask the store.

## What Is Protected

- **Who may read.** Reading a pod's earlier logs needs the **Read logs** permission in its namespace,
  as live logs do. KubeiQ checks it before asking the store.
- **The query.** KubeiQ writes it from the namespace, pod, container and time range. Nobody, and no AI
  model, can pass a query of their own.
- **Before an AI model.** Earlier lines get the same redaction of passwords, tokens and keys, and the
  same limits, as live logs.
- **Where requests go.** Only to the address you entered. Redirects are not followed, and cloud
  metadata addresses are refused. A request takes at most 10 seconds.
- **Public addresses only.** With `KUBEIQ_ALLOW_PRIVATE_SOURCES=false` in `~/kubeiq/backend/.env`,
  KubeiQ refuses log stores inside a private network or on its own machine, and **Test** no longer
  repeats what a store answered when it refuses. The default is `true`: a store inside your
  network is fine.
- **What is stored.** The source and its encrypted secret. Log lines are not kept, except the few
  quoted in a diagnosis.

A store that is down or slow never stops a diagnosis. The scan says what went wrong and goes on
without the earlier lines.

## Troubleshooting

| Test says | Do this |
|-----------|---------|
| It could not be reached | Check the address and port, and that KubeiQ's server can reach it. An address that only works inside the cluster (`loki.monitoring.svc`) cannot be reached by a KubeiQ outside it: expose it inside your network |
| It does not speak HTTPS on this port | Switch between `http://` and `https://` |
| Its certificate is not trusted | Add the CA certificate that signed it |
| Refused the sign-in (401) | Check the username, password or token. A Loki with tenants also needs the tenant ID |
| Does not allow this account to read these logs (403) | Give the account read access to the index or tenant |
| There is no Loki API at this address (404) | The address is missing a path (`/loki` behind some gateways) or has one too many |
| The address redirects elsewhere | Enter the final address |
| The answer is not one Loki gives | The address belongs to something else, such as Grafana. Use the store's own address |
| It has no label `pod` | Set the labels to the ones your logs carry; Test lists them |
| The index has no documents from the last 24 hours | Check the index pattern and the time field |

Tried with Loki 3.3. Not tried on a real Elasticsearch or OpenSearch yet: KubeiQ's tests ask a stand-in
that answers as they do. Tell us what your install needed.
