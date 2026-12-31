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
   metrics-server has a short published table; ingress-nginx is reported as information, with the
   project's announcement. These four rules were read against their sources on 2026-12-31. For
   every other known add-on the advisor shows the version it found and no link: a link stands
   for a page somebody read. It does not guess. Of several workloads with an add-on's image, the
   worst one is shown, so a look-alike image cannot answer for the real one.
5. **Provider dates and prices are off by default.** The calendar and prices in
   `products/upgrades/data.py` were written from memory and never read against the providers'
   pages. The page names the provider and links to its calendar. `KUBEIQ_UPGRADE_PROVIDER_DATES`
   shows the bundled table, worded "as of 2026-06, check your provider". Turn the default on
   only after someone has read the table against those pages.
6. **What could not be checked is listed**, under "Not Checked", and the verdict is not green
   while that list has an entry. That covers a forbidden list, an unreadable counter, the
   objects of a kind after the first 5,000 and workloads after the first 5,000. Every kind of
   every removal is looked at one of three ways, and a test holds the table to it: listed where
   it lives today, listed where it last lived (PodSecurityPolicy), or, for reviews and events
   that leave no object, read from the counter.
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
- The removed-API table was compared with the source of the Kubernetes deprecation guide on
  2026-12-31, row by row (26 rows; its newest section was v1.32). The page shows that day. The
  four add-on rules and the skew rule were compared with their pages the same day. What to use
  in place of v1 Endpoints and componentstatuses was not checked against a page; it carries no
  date, and the API server's own counter is what says they are deprecated.
- Not ready is also said when no kubelet version could be read, when the cluster lists no nodes,
  and when every kind KubeiQ asks for comes back "not found" (a proxy answering in the cluster's
  place). The metrics page is bounded by the bytes and seconds that arrive, whatever is in them.
- Anyone who may create a DaemonSet named like kube-proxy can make a blocker appear that is not
  one. It cannot make a real one disappear.
- A check is kept for a minute per cluster and target, in the API process. With several replicas
  each keeps its own.
- Support dates and prices were written in June 2026 from memory of the providers' pages and must be
  reviewed before they are quoted in marketing.
