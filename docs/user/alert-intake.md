# Alert Intake

Send KubeiQ the alerts you already have. When Alertmanager, PagerDuty or Opsgenie reports a problem,
KubeiQ investigates the workload the alert is about and links the diagnosis: the root cause and the
commands to fix it. It also takes [Falco's](#falco) security alerts. It is in the free core and set up by an admin under **Settings › Alert Intake**.

## Add a Source

1. Select **Add Source** and pick the tool.
2. Give it a **Name** and choose the **Clusters and Namespaces** its alerts may be about. Alerts about
   anything else start nothing.
3. Select **Add Source**. The secret is shown once, and **Setup** below it has the text for your tool with
   your KubeiQ's address and the secret filled in.

The secret only delivers alerts to this source. It opens nothing else in KubeiQ.

### Alertmanager

Add this to `alertmanager.yml` and reload it. Put the route first in your list of routes; with
`continue: true` your other receivers keep getting every alert.

```yaml
route:
  routes:
    - receiver: kubeiq
      continue: true
receivers:
  - name: kubeiq
    webhook_configs:
      - url: https://kubeiq.example.com/api/v1/alerts/<source-id>
        send_resolved: true
        max_alerts: 100
        http_config:
          authorization:
            type: Bearer
            credentials: <secret>
```

### PagerDuty

1. Under **Integrations › Generic Webhooks (v3)**, add a webhook with the URL from **Setup**.
2. Pick the events `incident.triggered`, `incident.reopened` and `incident.resolved`.
3. Add a custom header `Authorization` with the value `Bearer <secret>`.
4. PagerDuty shows its signing secret once. In KubeiQ select **Edit** on the source and enter it as
   **Signing secret**. From then on KubeiQ refuses requests PagerDuty did not sign.

PagerDuty sends an incident's title and service, not its labels. Either put them in the title, for
example `cluster=prod namespace=shop deployment=payment`, or add a [rule](#rules) for the service.

### Opsgenie

1. Add a **Webhook** integration with the URL from **Setup**.
2. Add a header `Authorization` with the value `Bearer <secret>`.
3. Turn on sending the alert's description and details, and send at least the actions **Create** and
   **Close**.

KubeiQ reads the cluster, namespace and workload from the details first, then from tags, the message and the
description written as `namespace=shop` or `namespace: shop`.

### Falco

KubeiQ takes Falco's alerts from falcosidekick, which you run next to Falco. Add this to falcosidekick's
`config.yaml` (with the Helm chart, under `falcosidekick.config`):

```yaml
customfields:
  cluster: "<the cluster's name in KubeiQ>"
webhook:
  address: https://kubeiq.example.com/api/v1/alerts/<source-id>
  minimumpriority: warning
  customHeaders:
    Authorization: "Bearer <secret>"
```

A source that covers one cluster does not need the `cluster` field. Falco alerts that reach KubeiQ through an
Alertmanager source are recognized too.

These are security events, not broken workloads, so KubeiQ treats them differently:

- They show in [Cluster Security](cluster-security.md#runtime-alerts), under **Runtime**. Cluster Doctor does
  not scan for them: "no problem found" would be the wrong answer to an intruder.
- They are never marked as resolved. Falco does not say when something is over.
- The same rule about the same workload is one alert with a count.
- Emergency, Alert and Critical show as critical, Error as high, Warning as medium, Notice as low.
  Informational and Debug are dropped.
- Alerts about a node have no namespace. A source gets them only when it covers all namespaces.
- To send critical ones to your channels, tick **Falco reports something critical at runtime** under
  [When to Alert](watch-and-alerts.md#when-to-alert). The message leaves the command line out.
- With **Let the AI model say what each alert may mean**, the model gets each alert once, at most 20 an hour,
  with known secrets masked.

## How an Alert Is Matched

KubeiQ takes the first of these labels an alert carries. Change them with **Edit** on the source.

| Part | Labels by default | Its value |
|------|-------------------|-----------|
| Cluster | `cluster`, `cluster_name` | The cluster's name in KubeiQ. Not needed when the source covers one cluster |
| Namespace | `exported_namespace`, `namespace` | Required. KubeiQ does not scan a whole cluster for an alert |
| Workload | `deployment`, `statefulset`, `daemonset`, `cronjob`, `job_name`, `workload`, `exported_pod`, `pod` | Without one, the alert gets the most severe problem in the namespace |

### Rules

A rule is for values that are not names in KubeiQ: when a label has this value, the alert is about the
cluster, namespace or workload you choose. For PagerDuty, the label `service` holds the service's name:

| Label | Value | Cluster | Namespace | Workload |
|-------|-------|---------|-----------|----------|
| `service` | `Payments API` | prod | `shop` | `payment` |

An alert that matches nothing is never guessed at. It is listed under **Alerts** on the source with the
reason and the labels it carries. Once you save a better mapping, KubeiQ tries it again.

## Where the Diagnosis Shows

- **Overview**: under the failing workload, "Alert from ..." with **Open Diagnosis**.
- **Cluster Doctor**: the investigation, marked "from an alert".
- **Settings › Alert Intake**, **Alerts** on the source: every alert and what became of it.
- **Your channels**, when you tick **An alert from another tool was diagnosed** under
  [When to Alert](watch-and-alerts.md#when-to-alert). It is off by default. Each workload is posted once per
  cooldown, and not when Watch already sent an alert about it.

People see an alert and its investigation only if a project lets them read that cluster and namespace.
Alerts that matched nothing are visible to admins only.

## Repeats and Limits

| What | Limit |
|------|-------|
| The same alert sent again | Counted, not investigated again. An alert that was resolved and comes back is |
| Several alerts about one namespace | One investigation |
| Investigations a source may start | 20 per hour, 2 at a time |
| Deliveries | 60 per minute per source (600 for Falco, which sends each event by itself), 512 KiB and 100 alerts each |
| Alerts kept | 14 days, 500 per source |

**The AI model is off for alerts** unless you turn on **Let the AI model look at what the rules cannot
explain** on the source. It then stays within the daily token budget. See [AI Model](ai-model.md).

Alerts with the severity `none` (`Watchdog` and `InfoInhibitor` in kube-prometheus) are dropped, and so are
messages KubeiQ sent itself that come back through another tool.

## Pause, Replace, Remove

- **Pause** accepts alerts and drops them, so your tool does not report errors.
- **Setup › Replace Secret** makes a new secret. The old one stops working right away.
- **Remove** also removes the source's alerts. Their investigations stay.

These, and refused deliveries (at most one line an hour per source and reason), are in
**Settings › Activity**.

## What Can Go Wrong

| Symptom | Cause and fix |
|---------|---------------|
| "Nothing received yet" | Your tool cannot reach the URL, or sends elsewhere. Check its log and that the address is right from where it runs |
| Your tool logs 401, or "The secret is wrong or was replaced" | Copy the header again: `Bearer`, a space, the secret. Replace the secret if it is lost |
| "The signature is missing or wrong" | The signing secret is of another webhook. Enter the one PagerDuty showed for this one |
| PagerDuty stopped sending | After three failed deliveries PagerDuty turns the webhook off for 24 hours. Fix the cause, then turn it on again in PagerDuty |
| "... is not a cluster of this source" | The label's value is not the cluster's name in KubeiQ. Rename it under **Clusters**, or add a rule |
| "No label names the namespace" | The alert is about a node or the cluster itself, or uses another label. Add the label under **Edit** |
| "Cluster unreachable: ..." | KubeiQ could not look. It tries again when the alert is sent again |
| "No problem found on ..." | The scan saw nothing wrong there: the alert may be about something KubeiQ cannot see, such as error rates, or it is over |
| "Cluster Doctor is not turned on ..." | This KubeiQ runs [without Cluster Doctor](install.md#choose-products), so nothing looks for the cause. Once it is on, the alert is looked at when it is sent again |
| "This source started 20 investigations in the last hour" | The hourly limit. The alert is looked at when it is sent again |
