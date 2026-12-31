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
| The number is far from the bill | Enter your discount, or prices per instance type. Committed-use and savings plans are not known to KubeiQ |

Turn the sampling off with `KUBEIQ_COST_SAMPLE_SECONDS=0`. The pages still work; the daily trend and
usage history stop growing.
