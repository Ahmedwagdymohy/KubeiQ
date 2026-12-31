# 0066 — GPUs and the autoscaler advisor: read, explain, change nothing

- **Status:** Accepted
- **Date:** 2026-12-31
- **Extends:** ADR 0060 (Cluster Cost), ADR 0061 (reading what already runs in the cluster)

## Context
Two parts of a cluster's cost are not about one workload's requests. GPUs cost many times what
CPU does, and who holds one is easy to lose track of. And the larger share of waste is at node
level: nodes that are mostly empty and never go, because something stops the autoscaler without
an error anywhere.

Vendors sell GPU packing and their own autoscalers for both. A small team first needs to see
what is there and why.

## Decision
**Both pages are read-only.** KubeiQ does not pack GPUs, does not drain nodes and does not change
Karpenter, the Cluster Autoscaler, an HPA or a VPA. It names the object and says what to do.

### GPUs
1. **Who holds a GPU comes from Kubernetes**: pods with `nvidia.com/gpu`, any `*/gpu` resource or
   a MIG slice, the nodes that offer them, the model from the node's labels, and whether the node
   shares GPUs by time-slicing or MIG.
2. **Money is the GPU part of the node's price** under the model of ADR 0060, with its basis
   shown. GPUs on a running node that no pod asked for are shown as "given to nobody".
3. **Whether a GPU is busy comes only from NVIDIA's DCGM exporter**, when it runs in the cluster.
   KubeiQ reads each exporter pod's metrics page through the API server, as it reads OpenCost.
   Without the exporter the page says "Not measured" and never guesses. **As with OpenCost (ADR
   0061), nothing is read until an admin confirms the exporter's namespace** for that cluster:
   KubeiQ shows the namespaces where pods look like the exporter (`gpu-operator` first) and
   reads only pods in the confirmed one. A pod with the exporter's label in any other namespace
   could otherwise report any GPU as idle. The confirmation names a namespace, so whoever may
   run pods in it decides what KubeiQ reads. One exporter that refuses or is silent does not
   stop the others from being read.
4. **Reading the exporter needs one more permission** (`pods/proxy` in the confirmed namespace
   only), because the exporter is one pod per node with changing names. KubeiQ's read-only role
   does not have it; the page gives the command, which an admin runs or does not. This is wider
   than the OpenCost grant, and the page says what it allows.
5. **"Idle" is half an hour of low readings, never one**: held for over an hour, and under 5%
   busy at every reading of the last 30 minutes. A model between two requests reads 0% too. The
   sampler reads the exporter every few minutes and remembers since when each pod has been low;
   one busy reading starts the count again, and so does a silence of more than 15 minutes (or
   two sampling intervals) between readings: with sampling off, readings come only when
   somebody opens the page, and two looks an hour apart are not an hour of low use. That
   memory is in the process, not in the database,
   so a restart starts it again and KubeiQ still does not claim "idle for a week".
6. **A notebook that has held a GPU for over a day is flagged** whether or not the exporter is
   there. What a workload is (notebook, model server, training) is read from its kind and image.
7. **What waits for a GPU** is listed with the reason: the scheduler's message for a pending pod,
   and Kueue's for a job it has not admitted, when Kueue is installed.

### Autoscaler advisor
8. **It explains why nodes stay**, each time naming the object and the nodes it holds, with the
   unused capacity on those nodes as an estimate:
   - a PodDisruptionBudget that never allows a disruption, or allows none right now,
   - pods marked `karpenter.sh/do-not-disrupt` or `safe-to-evict: "false"`, and nodes marked to
     stay,
   - pods with no controller, and pods with local storage (Cluster Autoscaler's rules only),
   - a Karpenter NodePool whose budget is 0, that never consolidates, that removes only empty
     nodes, that allows on-demand only or very few instance types,
   - an HPA at its maximum, one with nothing to decide, one that scales on a request its workload
     does not set, and an HPA and a VPA on the same signal.
9. **Which autoscaler runs is detected**, not configured. A managed autoscaler (GKE, AKS) does
   not show up inside the cluster, and the page says so instead of saying there is none.
10. **It needs access to the whole cluster.** The advice is about nodes, so someone with some
    namespaces does not get it.

## Not built
- DRA resource claims, KAI Scheduler and HAMi fractions, Volcano queues.
- Cost per million tokens from vLLM or llm-d metrics.
- GPU use over time, and so "idle for N days".
- The Cluster Autoscaler's own status ConfigMap and Karpenter's events, which say what it tried.

## Consequences
- The GPU page is useful without anything installed, and better with the DCGM exporter.
- PodDisruptionBudget selectors with expressions are reported without their nodes: KubeiQ matches
  label selectors only.
- Advice can be wrong where a managed autoscaler is configured differently from the defaults. The
  local-storage advice says to check first.
