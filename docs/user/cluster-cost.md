# Cluster Cost

Shows what a cluster costs a month as it runs now, who is charged for it and how much is idle. It needs
nothing installed in the cluster.

**These are estimates, not your cloud bill.** They come from public list prices or from prices you type
in. Negotiated discounts and commitments are only in them if you enter them, and network traffic and
support are never in them. Every number shows what it rests on.

## See What a Cluster Costs

1. Open **Cluster Cost** and choose the cluster at the top.
2. Read the cards: the monthly run-rate, how much of it is **Idle**, and where it goes (nodes, storage,
   load balancers).
3. Under **Who is charged**, group by **Namespace**, **Workload**, **Label** or **Node**.

| Word | What it means |
|------|---------------|
| A month | The present hourly cost times 730 hours: what a month costs if nothing changes |
| Idle | What the nodes cost beyond what workloads reserve or use. It is shown on its own, never spread over the workloads |
| List price | The public on-demand price of that instance type in its region |
| Generic rate | KubeiQ does not know the node's price and used the per-core and per-GB rates under **Prices** |
| Your prices | The number comes from your own price sheet |

A workload is charged for what it requests, or for what it uses when that is more, at the price of the
node it runs on. Without metrics-server only requests count, and the page says so.

If you can see only some namespaces, you see their rows and no cluster total, nodes or idle cost.

**All clusters** at the bottom lists every cluster you can see whole, with its run-rate.

**Last 30 days** adds up what KubeiQ saw each day. It starts when Cluster Cost first sees the cluster. A
day KubeiQ was off for part of is drawn lighter and counts only the hours it saw.

## Find Savings

**Savings** lists what costs money and does nothing, the most money first. The number at the top is
what ending all of it would save a month. Nothing is counted twice.

| Finding | When it appears |
|---------|-----------------|
| Idle workloads | Every pod uses under 5m of CPU, now and in every hour measured |
| Abandoned namespaces | Every workload in the namespace is idle |
| Requests far above use | A container requests at least twice what Right-Sizing recommends |
| Never became ready | No pod of the workload has been ready for a day |
| Empty nodes | Only DaemonSet pods run on the node |
| Volumes nothing claims | A persistent volume that is Available, Released or Failed |
| Claims no pod mounts | A bound volume claim no pod uses, older than a day |
| Load balancers with nothing behind | A LoadBalancer Service with no ready endpoint |
| Scaled to zero | A Deployment or StatefulSet at zero replicas for a week. No cost, listed so you can tidy up |

Open a finding to see what KubeiQ saw, what to do, and the command where one command does it.
KubeiQ changes nothing here.

Each finding says how sure it is. **Certain** rests on what Kubernetes reports. **Likely** rests on a
day or more of measurements. **Not sure yet** rests on less than a day: wait before you act.

System namespaces (`kube-system` and others ending in `-system`) and anything younger than a day are
left out. Idle is judged by CPU. KubeiQ does not see network traffic or disk activity, so ask the
owner before you remove something.

Savings are capacity. Lower requests and fewer pods free room on nodes. The bill falls when nodes are
removed: by the cluster autoscaler, by Karpenter, or by hand.

## Right-Size Requests

**Right-Sizing** lists the containers whose CPU or memory request is far from what they use, with the
request to set.

- **CPU** follows the level the busiest pod stays under 95% of the time.
- **Memory** is the highest use ever seen plus 15%. It is never set below that.
- A container that was killed for running out of memory in the last 14 days, or whose CPU sits at its
  limit, gets **more**. Those rows are marked and say what it costs.
- A change under 20%, or under 50m of CPU and 64 Mi of memory, is not listed.

Open a row to see the measurements, how long they cover and the command that sets the new values.
Read the notes first:

| Note | What it means |
|------|---------------|
| Java or Python | The process sizes its memory when it starts. Check the heap settings, then restart |
| Autoscaler | An autoscaler scales this workload on the same resource. Changing the request changes when it scales |
| Measured for hours | Less than a day of history. A daily or weekly peak may be missing |
| A first look | One measurement, taken now |
| No request | The container requests nothing, so the scheduler cannot plan for it |

**How sure** is "measured for a week" after about five days of history, "a day or more" after 24
hours and "under a day measured" before that. KubeiQ measures by itself once the cluster is connected and keeps 30 days. It needs
metrics-server in the cluster.

## Apply a Recommendation

KubeiQ can set the recommended requests itself. This changes the cluster, so it needs
[cluster changes](cluster-changes.md) turned on and a role that may apply fixes in that namespace.

1. Under **Right-Sizing**, open a row and select **Review and Apply**.
2. Read the review. The cluster has already tried the change without saving it. You see the fields
   that change, the YAML as it would be stored, warnings if Argo CD, Flux or Helm manages the
   workload, and what depends on it.
3. Choose how long KubeiQ watches the new pods (one hour to start with).
4. Select **Apply Change**. On a production cluster, type the cluster's name first.

The workload's pods are replaced with new ones under its own rollout rules. The change covers every
container of the workload that has a recommendation.

**KubeiQ puts the old values back by itself** if, during the watch, a new pod is killed for running
out of memory, keeps restarting, or does not fit on any node. Restarts and scheduling count only if
every pod was ready before the change; the review tells you when that is not so.

**Changes KubeiQ made** lists every change, who made it, how it ended and what it has saved so far.
Select **Take Back** to restore the old values yourself.

| Now | What it means |
|-----|---------------|
| Being watched | Applied. KubeiQ is watching the new pods |
| In effect | The watch ended with nothing wrong |
| Taken back by KubeiQ | A new pod got worse, and the old values are back. The reason is shown |
| Taken back | A person restored the old values |
| Changed by someone else | The values are no longer the ones KubeiQ set, so it left them alone |
| Needs a look | KubeiQ tried to put the old values back and the cluster refused. Check the workload |

If Argo CD or Flux manages the workload, make the same change in Git, or the next sync undoes it.

## Put a Namespace to Sleep Outside Working Hours

A development or staging namespace that is awake on weekdays from 08:00 to 19:00 sleeps two
thirds of the week. KubeiQ scales it to zero outside its hours and brings it back.

This changes the cluster, so it needs [cluster changes](cluster-changes.md) turned on and a role
that may scale workloads in that namespace. It is **not available on a cluster labelled
production**.

1. Under **Sleep**, select **Add Schedule**.
2. Choose the namespace, the days it is awake, the hours and the time zone.
3. Select **Set Schedule**. KubeiQ follows it from the next minute.

Outside the hours, KubeiQ sets every Deployment and StatefulSet in the namespace to zero replicas.
When the hours begin, each gets back the replicas it had.

| Left running | Why |
|--------------|-----|
| CronJobs, Jobs, DaemonSets | Only Deployments and StatefulSets sleep |
| Workloads Argo CD or Flux manages | They would start them again |
| Workloads annotated `kubeiq.io/sleep: "never"` | Their owner opted out |

- **Wake Now** wakes the namespace and keeps it awake for the time you choose.
- **Turn Off** and **Remove** wake the namespace first.
- A workload you start by hand during the night keeps the replicas you gave it.
- Every sleep and wake is in the activity log.

If KubeiQ is not running at wake time, the namespace stays asleep. Each sleeping workload carries
the replicas to give back, so you can wake it yourself:

```bash
kubectl -n staging get deploy,sts -o custom-columns='NAME:.metadata.name,REPLICAS:.metadata.annotations.kubeiq\.io/sleep-replicas'
kubectl -n staging scale deployment/web --replicas=2
```

## Find Out Why Nodes Are Not Removed

A cluster autoscaler removes a node only when every pod on it may be moved. One strict setting
stops that, and nothing reports it.

Open **Autoscaling**. KubeiQ names each thing that holds nodes in place, the nodes it holds and
what to do about it:

| KubeiQ says | What it means |
|-------------|---------------|
| Never lets a pod be moved | A PodDisruptionBudget allows zero disruptions, so its pods' nodes cannot be drained |
| Marked not to be moved | Pods or nodes carry an annotation that tells the autoscaler to leave them |
| No controller | Nothing would restart these pods, so the Cluster Autoscaler keeps their nodes |
| NodePool never consolidates | A Karpenter node pool's disruption budget is 0, or consolidation is off |
| Cannot measure what it scales on | A HorizontalPodAutoscaler scales on a request the workload does not set |

KubeiQ only advises here. It does not change your autoscaler and does not drain nodes.

An autoscaler that your cloud runs for you (GKE, AKS) does not show up inside the cluster.
**None found** then means KubeiQ cannot see it, not that it is off.

This page is about the whole cluster, so it needs access to every namespace.

## See Who Holds the GPUs

Open **GPUs** to see the cluster's GPUs, the workloads that hold them, what that costs and what is
waiting for one.

- **Given to nobody** is the cost of GPUs on running nodes that no pod asked for.
- **Waiting for a GPU** lists pending pods with the scheduler's reason, and jobs Kueue has not
  admitted with its reason.
- A notebook that has held a GPU for over a day is flagged.

Kubernetes knows who was given a GPU, not whether it is busy. For that, KubeiQ reads
[NVIDIA's DCGM exporter](https://github.com/NVIDIA/dcgm-exporter) when it runs in the cluster.
Then each workload shows how busy its GPUs are and how much GPU memory it uses, and a GPU that has
been held for over an hour and is under 5% busy is marked **Idle now**. That is a reading of the
moment, not of the past week.

If the exporter is installed and KubeiQ may not read it, the page shows one command to run. It
lets KubeiQ read pages of the pods in the exporter's namespace.

## Set a Budget

1. Open **Budgets** and select **Add Budget**.
2. Give it a name, choose the whole cluster or one namespace, and enter the amount for a month.

Each budget shows what was spent this month, the budget, and where the month ends if the cluster
keeps costing what it costs now. Only admins add and remove budgets. Everyone who can see the
cluster or the namespace sees its budgets.

**Spent** counts the days KubeiQ saw. If KubeiQ was connected or turned on in the middle of the
month, the forecast fills the missing days at today's rate and the card says so.

## Get Cost Alerts

Cost messages use the channels you already have. Under **Settings**, **Notifications**, turn on:

| Rule | When it speaks |
|------|----------------|
| A cost budget is nearly used, on course to be exceeded, or exceeded | Once a month for each of the three, per budget |
| A cluster or namespace costs clearly more a day than last week | At most once a day per cluster |
| Once a week | A digest per cluster: last week against the week before, idle cost, the biggest namespaces, savings found |

All three are off until you turn them on. Quiet hours and the channels chosen per cluster apply.

Under **Budgets**, **Alerts**, set how big a rise counts as an anomaly (30% and 5 a day to start
with; both must be exceeded) and when the digest goes out. An anomaly needs three full days of
history for the cluster or namespace.

## Use an OpenCost You Already Run

If a cluster runs OpenCost (or Kubecost), KubeiQ finds it and takes its node and disk prices. You
install and configure nothing. Rows priced this way say **OpenCost**.

KubeiQ reads OpenCost through the Kubernetes API with its own account. If that account may not read
it, **Overview** says so and shows the command that allows it. The command grants access to that
one service only:

```bash
kubectl -n opencost create role kubeiq-opencost --verb=get \
  --resource=services/proxy --resource-name=opencost:9003
kubectl -n opencost create rolebinding kubeiq-opencost \
  --role=kubeiq-opencost --serviceaccount=kubeiq:kubeiq
```

Use the namespace and service name of your OpenCost. If you connected the cluster with your own
kubeconfig or cloud identity, bind the role to that user instead of the service account.

- Your own price for an instance type, and **Only my prices**, still win over OpenCost.
- The discount in your price sheet is not applied to OpenCost's prices.
- A node OpenCost has no price for is priced from KubeiQ's table.
- To ignore OpenCost, clear **Use the OpenCost in the cluster** under **Prices**.

KubeiQ takes prices from OpenCost, not its reports. Past allocation, cloud bill reconciliation and
costs outside the cluster stay in OpenCost.

## Set Your Prices

As an admin, open **Prices**.

- **Public list prices** (the default): nodes whose instance type and region are known get their list
  price. Others get the rates on this page.
- **Only my prices**: every node is priced by the rates on this page. Use it for your own hardware.
- **Rates**: one CPU core, one GB of memory and one GPU an hour, one GB of storage a month, one load
  balancer an hour. They start at OpenCost's defaults.
- **Currency and discounts**: the currency, what one US dollar is in it, your discount on list prices,
  and how much less spot nodes cost (60% until you change it).
- **Prices of your own**: a price for an instance type or a storage class, one per line.

Saving changes every number on every page. It is recorded in the activity log.

## Update the Price Table

KubeiQ ships with a table of public on-demand prices for AWS, Azure and Google Cloud, and never
downloads prices by itself. **Prices** shows the day the table was made. Each release has a new one.

To update without upgrading, build a table on any machine with internet access and load it:

```bash
cd backend && uv run python tools/update_cost_prices.py --out prices.json.gz
```

Then select **Load a Newer Table** under **Prices**. A table older than the shipped one is ignored.
**Use the Shipped Table** goes back.

## What Can Go Wrong

| What you see | Why |
|--------------|-----|
| Every node says **Generic rate** | The nodes have no `node.kubernetes.io/instance-type` and region labels (kind, minikube, bare metal). Enter your prices |
| Pods "show as free" | They request no CPU or memory and the cluster has no metrics-server |
| "Not counted: persistentvolumeclaims" | KubeiQ's account may not read that kind. Apply the latest read-only role |
| Savings shows no idle or over-requested workloads | The cluster has no metrics-server, so KubeiQ cannot see use |
| A recommendation looks too low | It rests on what was measured. Check "measured for" and the notes; a monthly peak may not be in it yet |
| The number is far from the bill | Enter your discount, or prices per instance type. Committed-use and savings plans are not known to KubeiQ |

Turn the sampling off with `KUBEIQ_COST_SAMPLE_SECONDS=0`. The pages still work; the daily trend and
usage history stop growing.
