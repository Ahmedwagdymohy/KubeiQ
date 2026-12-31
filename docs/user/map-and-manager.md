# Overview, Map and Tables

## Arrange the Overview

**Edit Layout** on Overview (on windows at least 1280 pixels wide) lets you put the cards where you
want them:

- Drag a card by its name to move it. With **Cards**, the clusters move the same way, and the sort
  becomes **My order**
- Drag the right edge of a card to make it wider or narrower. Double-click the edge for the usual width
- With the keyboard: Tab to a card's name or edge and use the arrow keys

Changes are saved for you as you make them and follow you to other browsers. Each card size (Glance,
Standard, Detailed, Full) keeps its own widths. **Reset Layout** brings the usual layout back. On
smaller windows the cards keep your order and use the usual widths, in one column on a phone.

## Group the Cluster Map

**Group by** in the toolbar decides what one card stands for:

| Group by | A card is |
|----------|-----------|
| App | Objects connected to each other: a Deployment with its pods, Services, config and volumes |
| Namespace | Everything in a namespace (with **All namespaces**) |
| Node | The pods on one node. Pods no node has taken yet are under **Not scheduled** |
| App label | Objects with the same `app.kubernetes.io/instance` label, which Helm sets to the release name. The same name in two namespaces is two groups |

Click a card to open it. The path at the top left leads back. The grouping is part of the address,
so a link opens the same view.

A closed card shows its pods as dots, the ones with problems first: a red diamond is broken, an amber
square needs attention, a blue circle is healthy. After nine dots comes the number of the other pods.
Point at the dots to read the counts.

The map also shows NetworkPolicies, Gateways, HTTPRoutes and GRPCRoutes, and the volume claims of a
StatefulSet. A cluster without the Gateway API simply has none of those.

## Show What Limits Network Traffic

**Network** in the toolbar turns on a layer: the second line of each card says who can reach the
workload.

| Label | Meaning |
|-------|---------|
| Open to all | No network policy selects it, or one does and allows everything |
| Outgoing open | Incoming traffic is limited, outgoing is not |
| Partly open | Policies cover only some of its pods |
| Limited, Closed | Only what its policies allow, or nothing |
| Node network | It uses the node's network, which network policies do not cover |
| Not known | KubeiQ cannot tell. The line under the toolbar says why |

Click a workload for both directions, the policies by name and, with Istio, mutual TLS. The same data
is a table in [Cluster Security](cluster-security.md#network).

## Large Clusters

With more than 1,000 objects, **All namespaces** opens grouped by namespace and refreshes every 30
seconds instead of 10. One level draws at most 300 cards, the ones with problems first, and the map
says how many it left out. Search, **Problems Only** or opening a group shows the rest. **Expand
All** is available up to 600 objects.

## Columns in Cluster Manager

**Columns** above a list shows, hides and reorders its columns. Drag the right edge of a header to
resize a column, or Tab to the edge and use the left and right arrow keys (with Shift for bigger
steps). Double-click the edge, or press Enter on it, and the column fits its content again. All of it
is saved for you, per kind. **Reset** in the Columns menu forgets it.

## Certificates, Autoscalers, Gateways and Rollouts

For the add-ons below, Cluster Manager shows more than YAML: a list with the columns that matter,
and an **Overview** tab that says in plain words what state the object is in and why.

| Add-on | Kinds | What the list shows |
|--------|-------|---------------------|
| cert-manager | Certificates, Issuers, Cluster Issuers | Status, when it expires and renews, the issuer, the Secret |
| KEDA | Scaled Objects | Status, the workload it scales, the triggers, replicas now and wanted, the range |
| Karpenter | Node Pools, Node Claims | Status, nodes and capacity in use, limits; for a claim its node, pool, instance type, zone |
| Gateway API | Gateways, HTTP Routes | Status, class, addresses, listeners, attached routes; for a route its hostnames, gateways and backends |
| Argo Rollouts | Rollouts | Status, strategy, the step it is on, the canary weight, ready replicas |

A kind is in the list on the left only when the cluster has it: certificates, issuers, gateways and
routes under **Network**, scaled objects under **Config**, node pools and claims under **Cluster**,
rollouts under **Workloads**.

The **Overview** tab of one object has:

- The status and one sentence about it. When something is wrong, the sentence ends with what the
  controller itself reports
- The facts of the list, and a few more
- **Related**: the objects it depends on, as links. A certificate links to its issuer and its
  Secret, a route to its gateways and backend Services, a scaled object to its workload
- **Conditions**: each one with what it means, how long it has been so, and the controller's own
  message when it is not met

The status is about what matters, not only what the controller says. A certificate that is past its
date is **Expired** even while its Ready condition is still true, and one with less than 14 days
left is **Expires soon**.

KubeiQ only reads these objects. A Secret that a certificate points to is a link; its content is
never read.

| What you see | What to do |
|--------------|------------|
| The kind is missing from the list | The cluster does not have that add-on's definitions, or KubeiQ's list of kinds is up to five minutes old |
| A message that KubeiQ may not read the kind | The cluster was connected before KubeiQ could read these kinds. Run the connect command for it again ([Connect Clusters](connect-clusters.md)); it only adds read access |
| **Replicas** is empty for a scaled object | KEDA has not created the autoscaler yet, or the object is not ready |
| Status **Waiting** or **Not attached** | No controller has reported on the object. Check that the gateway class, or the gateway a route names, exists |

## Namespace Overview

The first entry of the kind list in Cluster Manager shows one namespace on a page:

- Workload health: the same counts as on Overview and in Cluster Doctor
- CPU and memory used, against the limits, or against the requests while some container has no limit
- ResourceQuotas and how full they are, and the default limits from LimitRanges
- Recent warnings, and links to Cluster Doctor, the map, the timeline and the objects

With **All namespaces** it lists them, the ones with problems first. Usage needs metrics-server;
without it the page says so and shows requests and limits only.

## Helm Releases

**Helm Releases**, below Namespace Overview, lists what was installed with Helm: status, revision, how
many revisions Helm keeps, chart and last change. Failed and stuck releases come first. Open one for:

- What went wrong and the commands that get out of it
- Its objects with their health, also the ones in other namespaces that you may see
- Its revisions, and the rollback command for each one that worked
- `helm history` and `helm get values`, filled in and ready to copy

KubeiQ does not run Helm. You run the commands yourself, with your own access. They work with Helm 3
and Helm 4.

| Status | Means |
|--------|-------|
| Failed | The last install, upgrade or rollback failed. Helm does not undo it by itself |
| Stuck | Helm was stopped in the middle, for example by a cancelled pipeline. It refuses every upgrade ("another operation is in progress") until you roll back. KubeiQ says so after 10 minutes |
| Installing, Upgrading, Rolling back | A change that started less than 10 minutes ago |
| Unknown | KubeiQ could not read Helm's record |

**Values are never read.** Helm keeps each revision in a Secret together with the chart's values. KubeiQ asks
for the labels of that Secret only, and treats releases kept in ConfigMaps the same way.

**Clusters connected with `connect.sh`** give KubeiQ no access to Secrets, and Kubernetes cannot allow
their labels without their values. There KubeiQ lists the releases it recognises by the objects they
installed, with their chart. Status and revisions are unknown, and `helm list` shows them.

What is not there: charts that Argo CD installs (it leaves no release), and in a release's objects its
custom resources and hooks. The chart comes from the `helm.sh/chart` label. With dependencies, all charts
are named; without the label it is unknown.

## Port-Forward

The **Overview** tab of a Service, a pod, a Deployment, StatefulSet, DaemonSet or ReplicaSet has a `kubectl
port-forward` command for each of its ports. Run it on your computer and open the address under it. Ports
below 1024 get a local port you may use without being an administrator: 80 becomes 8080, 443 becomes 8443.

It uses your own access to the cluster, which needs permission to forward ports. KubeiQ does not open the
app itself: an app served through KubeiQ's address could act with your KubeiQ session.

## Logs of Several Pods

The **Logs** tab of a Deployment, StatefulSet, DaemonSet, ReplicaSet, Job or Service opens on **All
pods**: the logs of every pod as one stream, in time order. Each line starts with its pod, in that
pod's colour. Choose one pod in the first menu to read it alone, with **Before last restart** and
**Analyze**.

- **Following** keeps up with a rollout. New pods join when their containers start, from their first
  line. Pods that are gone leave the list, and the lines they wrote stay.
- **Filter lines** shows only the lines that contain the text, or that come from a pod with that name.
  Click a pod under the tools to hide it or show it again.
- **Following** pauses and resumes. While paused, new lines wait and are counted.
- **Change**, next to the selector, follows any label selector in the same namespace instead, for
  example `app in (web, api)` or `tier=front,!canary`. Leave it empty to go back to the workload.
- **Copy** and **Download** take what is shown, with the pod's name on each line.

It needs the **Read logs** permission in that namespace. KubeiQ checks it again every 30 seconds
while the view is open: when your role or project changes, or your session ends, the view closes
and says so.

| Limit | Value |
|-------|-------|
| Pods followed at once | 20 (and 40 containers). The page says "Following 20 of 57 pods"; a narrower selector chooses which |
| Earlier lines per container | 10, 50, 100 or 500 |
| Lines kept in the page | 5,000; the oldest go first |
| A pod that writes faster than a page can show | Its oldest lines are left out, and a note in the stream says how many. The other pods are not held up |
| One line | 4,000 characters |
| Views open at once | 2 per person, 16 for everyone |

Closing the tab or the panel closes the streams to the cluster. Lines of the same instant from
different pods can come in either order: each node stamps its own lines.

Lists in Cluster Manager update by themselves in the same way, through a watch that stays open.
KubeiQ asks every 30 seconds whether you may still read the kind and closes the watch when you may
not. One person can keep 12 lists live at once, everyone together 96. A list beyond that still
works: it refreshes every few seconds instead.

### Earlier Logs

When a [log source](log-sources.md) covers the cluster, a pod's **Logs** tab gets a second menu:
**Live**, or the last hour, 6 hours, 24 hours or 7 days as Loki, Elasticsearch or OpenSearch kept them.
Search, wrap, copy and download work the same. It needs the same **Read logs** permission as live logs.
