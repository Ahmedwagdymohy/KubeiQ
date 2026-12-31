# 0060 — Cluster Cost: a module that prices a cluster from what Kubernetes already says

- **Status:** Accepted
- **Date:** 2026-12-31
- **Extends:** ADR 0006 (products are modules), ADR 0015 (usage history), ADR 0037 (product flags)

## Context
Teams ask "what does this cluster cost and where is the waste" before they ask anything else about
cost. The tools that answer it want something installed first: OpenCost and Kubecost run in the
cluster, KRR needs Prometheus, the paid optimisers need an agent with write access. KubeiQ already
reads nodes, pods and metrics-server through its read-only role. That is enough for a credible
estimate, as long as the page never pretends the estimate is the bill.

## Decision

### The module
1. **Cluster Cost is a product** like the others: `products/cost/`, the page `/cost`, the API under
   `/api/v1/cost`, the id `cost` in `KUBEIQ_PRODUCTS`. It uses only platform code and imports no other
   product. It is free core. What is paid later (scheduled chargeback reports, ledger export) will be
   about organisation and scale, as everywhere else.
2. **No prerequisite.** It works with the Kubernetes API alone. metrics-server adds usage. Nothing is
   installed in the cluster, and the read-only role needs nothing new.

### Prices
3. **A public price table ships with the app** (`products/cost/assets/prices.json.gz`): on-demand,
   Linux, per hour, in US dollars, for every instance type and region of AWS, Azure and Google Cloud
   that their public price pages list (about 120,000 prices, 0.5 MB packed). A node is matched by its
   `node.kubernetes.io/instance-type` and `topology.kubernetes.io/region` labels and the cloud in its
   `providerID`.
4. **KubeiQ never fetches prices at runtime.** A self-hosted tool should not call out by surprise, and
   an air-gapped one cannot. `backend/tools/update_cost_prices.py` rebuilds the table from the public
   pages (no account, no key); it runs before each release. An admin can load a newer table into a
   running KubeiQ under **Prices**. A loaded table is checked field by field, is used only while it is
   newer than the shipped one, and can be dropped again.
5. **A price sheet in the free core.** Admins set per-resource rates (a core, a GB of memory, a GPU, a
   GB of storage a month, a load balancer), a price per instance type or storage class, a discount on
   list prices, a spot discount, and the currency. "Only my prices" prices every node from the sheet:
   that is the on-prem mode. Kubecost keeps custom pricing for its Enterprise plan; here it is free
   because a cost page that is wrong for on-prem is not useful.
6. **The default rates are OpenCost's defaults** (0.031611 a core-hour, 0.004237 a GB-hour, 0.95 a
   GPU-hour, 0.04 a GB-month). A cluster nobody configured gets the number OpenCost would show.
7. **Currency is a label and one factor.** List prices are US dollars; the sheet says what one dollar
   is in the chosen currency. Rates typed into the sheet are already in that currency. KubeiQ fetches
   no exchange rates.
8. **Spot nodes** (Karpenter, EKS, GKE and AKS labels) are the list price less the sheet's spot
   discount, 60% until an admin changes it. Spot prices move by the minute and are not in any table.

### Allocation
9. **A pod pays for what it reserves:** `max(request, usage now)` of CPU and memory, plus its GPUs, at
   the rates of the node it runs on. This is OpenCost's rule, so the two can be compared. Without
   metrics-server it is requests alone, and the page says so. A pod that is not on a node costs
   nothing; a finished pod costs nothing.
10. **One node price is split over CPU, memory and GPU** in proportion to what each would cost at the
    per-resource rates (OpenCost's method). The parts always add up to the node's price.
11. **Idle is shown, never spread.** What a node costs beyond what its pods are charged is idle. It
    has its own number and is not added to the workloads: spreading it hides the thing people came to
    find. Pods that together are charged more than their node costs are scaled back to its price.
12. **Storage and load balancers:** a claim costs its capacity times the rate of its storage class,
    and goes to the workload that mounts it. A volume no claim holds is still paid for. A Service of
    type LoadBalancer costs the hourly rate. Network traffic is not priced: nothing in the Kubernetes
    API measures it.

### Honesty
13. **Every number says what it rests on:** `list` (the public price of that instance type and
    region), `generic` (per-resource rates, the node is not in the table), `custom` (the price sheet),
    `opencost` (read from an OpenCost in the cluster, ADR 0061) or `mixed`. The page's first line
    says these are estimates and not the cloud bill, and names what is left out: negotiated discounts
    unless typed in, commitments, traffic, support.
14. **Money is a monthly run-rate:** the present hourly rate times 730. It answers "what does this
    cost if it stays as it is", which is the question a change is judged by.

### History
15. **Cluster Cost keeps its own usage history**, because ADR 0015's samples are per cluster and
    right-sizing needs them per container. Every five minutes (`KUBEIQ_COST_SAMPLE_SECONDS`) each
    cluster in a project is read once. Per container of each workload one row an hour holds the
    number of samples, the busiest pod's peak and the mean, for CPU and memory, for 30 days.
    Pods nobody owns and one-off Jobs come and go under new names, so they are kept as one series
    per namespace and container, not one each. The history is added up by the database (sums,
    peaks and the 95th percentile with a window function), never loaded row by row. One sample
    of a cluster per interval is claimed in the database (`cost_leases`), and the time a sample
    stands for is measured from the last sample by any replica, kept there too, so several API
    replicas taking turns do not count the same minutes twice.
16. **`UsageHistory` is the one interface** right-sizing asks (`products/cost/usage.py`): what each
    container used over a window, and the cluster's use over time. Today one provider answers from
    KubeiQ's own tables. A Prometheus-compatible source becomes a second provider in the same list;
    nothing that reads the interface changes.
17. **Each day's cost is added up from the samples** (`cost_daily`: the cluster, idle, and each
    namespace). A day KubeiQ did not see all of keeps its real number of hours; gaps are never
    filled in, and a day never holds more than 24.

### Access
18. **Someone who sees the whole cluster sees everything.** Someone with some namespaces sees those
    rows, with no nodes, no idle and no cluster total. The fleet lists only clusters a reader sees
    whole. Prices are set by admins and recorded in the activity log.

## Consequences
- A new install shows a monthly number for a connected cluster on the first page load.
- The number is a list-price estimate. It will differ from the bill by the discounts and commitments
  nobody typed in, and the page says that rather than hiding it.
- Nodes without the standard labels (kind, bare metal) are priced at generic rates until an admin
  fills in the sheet.
- Reading a cluster costs about fifteen list calls every five minutes. On very large clusters each
  kind stops at 50,000 objects.
- The price table grows the image by half a megabyte and ages between releases; the page shows its
  date.

## Alternatives considered
- **Embed OpenCost.** It is Apache-2.0 and good, but it is a second server with its own storage, and
  "install OpenCost first" is the prerequisite this module exists to remove. KubeiQ reads one that is
  already there (ADR 0061).
- **Fetch prices from the clouds at runtime.** Fresh, but a surprise for whoever runs KubeiQ, and
  three APIs to keep working. A file is boring and auditable.
- **Spread idle over workloads.** Makes rows add up to the total, and hides the largest single
  saving.
