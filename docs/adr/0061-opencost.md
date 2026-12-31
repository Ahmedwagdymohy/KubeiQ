# 0061 — An OpenCost in the cluster is read for its prices, never required

- **Status:** Accepted
- **Date:** 2026-12-31
- **Extends:** ADR 0060 (Cluster Cost)

## Context
Many clusters already run OpenCost (or Kubecost, which contains it). It knows things KubeiQ's
shipped price table cannot: the account's real node prices on some clouds, spot prices as they are
now, and the custom prices its operator typed in. A team that has it should not get a second,
different number from KubeiQ. A team that does not have it must not be asked to install it.

## Decision
1. **Suggest, never trust, never require.** Each time Cluster Cost reads a cluster it looks for
   Services named or labelled `opencost` (or Kubecost's `cost-analyzer`) with port 9003, and shows
   an admin what it found, the usual namespaces (`opencost`, `kubecost`) first. **It reads none of
   them until an admin confirms one**, by namespace and name, per cluster (`PUT /cost/sources`,
   recorded in the activity log). Anyone who may create a Service in some namespace could
   otherwise pose as OpenCost, set every price on the page, and have the API server fetch a page
   from a backend they chose. A confirmed Service that is gone is said to be gone; nothing else
   takes its place. **What is confirmed is a namespace and a Service name, not an identity:**
   whoever may change Services or pods in that namespace decides the prices KubeiQ shows.
   Confirm only a namespace whose access is as tight as the numbers matter.
2. **KubeiQ takes prices from it, not sums.** It reads OpenCost's metrics page and uses
   `node_total_hourly_cost`, `node_cpu_hourly_cost`, `node_ram_hourly_cost`,
   `node_gpu_hourly_cost` and `pv_hourly_cost`. Allocation, idle cost, waste and right-sizing are
   still KubeiQ's own sums with those prices. One model on every page, and the same numbers whether
   or not OpenCost is there, only better priced.
3. **The metrics page, not the allocation API.** The metric names have been stable for years and
   need no Prometheus query from KubeiQ. The allocation API answers a different question (what a
   past window cost) and would put a second model next to the run-rate.
4. **Read through the API server's service proxy** with the account KubeiQ already uses. No
   address, no port-forward, nothing exposed. At most 8 MB of the page are read, from the
   connection itself: the body is never loaded whole. A mistake in KubeiQ's own reader is
   logged as an error and shown as "KubeiQ could not read its answer", not "it did not answer",
   and like every other failure it leaves the page priced from KubeiQ's own table.
5. **The read-only role is not widened for it.** `services/proxy` on every Service would let
   KubeiQ call any workload in the cluster. When KubeiQ may not read OpenCost, the page says so and
   shows one command that grants `get` on that one Service's proxy and nothing else.
6. **Never an error.** OpenCost missing, unreadable, slow or without prices yet: the cluster is
   priced from KubeiQ's own table and the page says which. A node OpenCost has no price for falls
   back the same way, so one cluster can mix both, and each row says what it rests on.
7. **Numbers carry the label "OpenCost".** The price sheet's "prices of your own" per instance type
   and "only my prices" still win: what an admin typed into KubeiQ is the most deliberate source.
   The discount in the sheet is not applied to OpenCost's prices, which already are what OpenCost
   believes is paid. OpenCost's prices are taken to be in US dollars and converted with the sheet's
   rate.
8. **An admin can turn it off** under Prices ("Use the OpenCost in the cluster").

## Consequences
- Existing OpenCost users get agreement between the two tools on what a node costs.
- KubeiQ does not show OpenCost's historical allocation, its cloud-bill reconciliation or its
  out-of-cluster costs. Those stay in OpenCost.
- Load balancers stay priced from the sheet: OpenCost's metric for them is per service and not
  present in every version.
- Not yet tried against every OpenCost version. The parser ignores what it does not know.
