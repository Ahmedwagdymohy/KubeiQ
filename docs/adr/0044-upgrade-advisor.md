# 0044 — Upgrade Advisor: a read-only product that says what the next Kubernetes version breaks

- **Status:** Accepted
- **Date:** 2026-12-31
- **Extends:** ADR 0006 (products are modules), 0034 (Helm release records are never read), 0037 (`KUBEIQ_PRODUCTS`)

## Context
Kubernetes ships three minor versions a year and managed services charge several times the normal
price for clusters that stay behind. The work before an upgrade is always the same four questions:
which manifests still use API versions that are gone, which add-ons must move first, are the nodes
within the allowed skew, and what does waiting cost. Teams answer them with a mix of Pluto, kubent,
provider consoles and spreadsheets.

## Decision
1. **A new product module, `upgrades`** (code in `products/upgrades/`): page `/upgrades`, API `GET /api/v1/upgrades`, on by
   default, switched with `KUBEIQ_PRODUCTS`. It imports no other product. It needs no AI model
   and never changes the cluster.
2. **Removed APIs are found from `managedFields`.** Every object records which manager wrote it
   and with which API version. An object written with `policy/v1beta1` keeps working after 1.25,
   because the cluster stores it as `policy/v1`; the outage comes with the next `helm upgrade` or
   `kubectl apply` of the old manifest. So the advisor lists each kind's objects as metadata only
   and reports the ones whose writers (Helm, kubectl, Argo CD, an operator) still use a removed
   version, with who wrote it. `kubectl`'s last-applied annotation is read the same way.
   This needs no access to Helm's release records, which KubeiQ never reads (ADR 0034).
3. **Old API calls are read from the API server's own counter**
   (`apiserver_requested_deprecated_apis`), when KubeiQ's account may read `/metrics`. It finds
   clients no manifest shows, and it covers Kubernetes versions newer than KubeiQ's own table,
   because the API server names the removal release itself.
4. **Add-ons get a verdict only where a rule is certain.** Cluster Autoscaler must match the
   cluster's minor version; kube-proxy and kubelets follow the version skew policy;
   metrics-server has a short published table; ingress-nginx is reported as retired. For every
   other known add-on the advisor shows the version it found and links to the project's own
   compatibility table. It does not guess.
5. **Support and cost come from a dated calendar.** Provider, standard and extended support dates
   and the price difference are in `products/upgrades/data.py`, each table with the month it was
   checked, and the page prints that month. A version outside the calendar gets "not in KubeiQ's
   calendar" and a link, never an estimated date.
6. **What could not be checked is listed**, under "Not Checked", and the verdict says so. A
   forbidden list or an unreadable counter never reads as "fine".
7. **Whole-cluster read access is required.** Upgrading is a matter of the whole cluster.
8. **The data is our own.** The tables are written from the Kubernetes deprecation guide, the
   version skew policy and the providers' pages. No data or code is taken from Pluto or kubent.

## Consequences
- The removed-API table ends at Kubernetes 1.32. For later targets the page says so and points at
  the API server's counter, which stays correct.
- A manifest in git that was never applied is not seen. Neither is a chart whose objects were
  since rewritten with a current version by another manager: the finding goes away once the
  object is written correctly, which is the right moment.
- In-app Helm upgrades stay out (founder decision). The advisor gives the command to read the
  object and says what to change in its source.

## Limits, stated plainly
- Run for real against kind only (one node, no deprecated writers, no managed provider). EKS, GKE
  and AKS detection and the support calendar are covered by tests, not by a run on those services.
- Support dates and prices were written in June 2026 from the providers' public pages and must be
  reviewed before they are quoted in marketing.
