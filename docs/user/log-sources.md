# Log Sources

> **Preview.** Log sources are tested against stand-in stores, not yet against every real Loki,
> Elasticsearch and OpenSearch setup. Tell us what you find.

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
4. Choose the **Clusters** it holds logs of. For more than one cluster, or **Every cluster**, also
   enter the **Cluster label** (see [One Store for Several Clusters](#one-store-for-several-clusters)).
5. Select **Test**, then **Add Source**.

| Field | For | What to enter |
|-------|-----|---------------|
| Tenant ID | Loki with tenants | Sent as `X-Scope-OrgID` |
| Index | Elasticsearch, OpenSearch | An index or pattern, such as `logstash-*` or `logs-app-*,logs-web-*` |
| CA certificate | HTTPS with a private certificate authority | The CA's certificate in PEM form. There is no switch to skip the check |
| Cluster label (Loki) or Cluster field | A store that holds several clusters | The label that tells the clusters apart, for example `cluster` or `kubernetes.cluster_name`, and its value for each cluster |

The password or token is encrypted and never shown again. Changing the address or the way to sign in
asks for it again.

## One Store for Several Clusters

Two clusters often have the same namespace and pod names. When their logs are in one store, only the
cluster's label tells them apart, so KubeiQ adds it to every read and drops any line in the answer
that carries another value.

- A source for **more than one cluster**, or for **Every cluster**, cannot be saved without the
  **Cluster label**.
- Each cluster has its own **value** of that label. Leave a value empty and KubeiQ uses the cluster's
  ID as shown in the field. Two clusters cannot share a value.
- A cluster whose value matches nothing in the store gets no earlier logs. It never gets another
  cluster's.
- A source that names **one cluster** needs no label, as long as the store holds that cluster only.
  **Test** warns when it finds logs of several clusters there (it looks at the usual names, such as
  `cluster` and `kubernetes.cluster_name`), and when a value you entered is not in the store.
  Without a label KubeiQ cannot tell clusters apart: if the store also holds another cluster, that
  cluster's lines for a pod of the same name and namespace are shown as this cluster's. The form
  says so under the label.
- With Elasticsearch and OpenSearch the cluster field must be part of the stored document, like the
  namespace and pod fields.

**Sources added before this rule.** A source that covers several clusters and has no cluster label,
or one value for all of them, is no longer used: the log view offers no range and diagnoses go on
without earlier lines. **Settings › Log Sources** marks it and says what to fill in. Edit it, enter the
label and each cluster's value, and save. A source that names one cluster works as before.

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
  as live logs do. KubeiQ checks it before asking the store. In the Logs tab the lines are shown as
  they were written, also like live logs, and reading them is not listed in Activity.
- **One cluster at a time.** A read never includes another cluster's lines
  (see [One Store for Several Clusters](#one-store-for-several-clusters)).
- **Only the pod that was asked about.** Whatever a store answers, KubeiQ keeps only the lines
  whose namespace, pod and container are the ones it asked for.
- **The query.** KubeiQ writes it from the namespace, pod, container and time range. Nobody, and no AI
  model, can pass a query of their own.
- **Before an AI model.** Earlier lines get the same redaction of passwords, tokens and keys, and the
  same limits, as live logs.
- **Where requests go.** Only to the address you entered. Redirects are not followed, and cloud
  metadata addresses are refused. A request takes at most 10 seconds.
- **Public addresses only.** With `KUBEIQ_ALLOW_PRIVATE_SOURCES=false` in `~/kubeiq/backend/.env`,
  KubeiQ refuses log stores inside a private network or on its own machine, and **Test** no longer
  repeats what a store answered when it refuses. A name that cannot be found and an address
  inside a private network get the same message, `... is not a public address`. The default is `true`: a store inside your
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
| This store holds logs of several clusters | Set the cluster label to the one named, and give each cluster its value |
| No logs of the last 24 hours have `cluster` = ... | The value is not one the store has. Test lists the ones it has; enter the right one for that cluster |
| It covers more than one cluster and has no label that tells them apart | Edit the source and set the cluster label, or name one cluster only |
| The index has no documents from the last 24 hours | Check the index pattern and the time field |

Tried with Loki 3.3. Not tried on a real Elasticsearch or OpenSearch yet: KubeiQ's tests ask a stand-in
that answers as they do. Tell us what your install needed.
