# 0053 — Fleet: search, inventory and compare across clusters

- **Status:** Accepted
- **Date:** 2026-12-31
- **Builds on:** ADR 0003 (cluster access), ADR 0019 (fingerprints, comparing pod templates),
  ADR 0034 (Helm records are treated like Secrets), ADR 0036 (permissions)

## Context
KubeiQ showed one cluster at a time. The command palette searched the cluster in scope, and only
with Cluster Manager on. Three questions that span clusters had no answer: where is this object,
what does each cluster run, and how does staging differ from production. Competing answers work
from a copy: Karpor indexes clusters into its own store, the EKS Dashboard refreshes every 12 hours.

## Decision

### Where it lives
1. **Fleet is platform code**, not a product: `kubeiq/fleet/` and three routes beside the health
   route in `api/v1/fleet.py`. It is always on, imports no product, and its page (`/fleet`) is in
   the sidebar with the other platform pages. A result links into Cluster Manager through
   `ProductLink`, so with that product off the names are plain text.
2. **It asks the clusters live and stores nothing.** No index, no table, no migration, no
   background work. A fleet answer is as current as the clusters, and there is no second copy of
   object names to protect, expire or keep per tenant.
3. **Its clusters are the ones of the caller's projects**, as in every list: hidden clusters are
   not asked, and an admin gets the clusters that are in a project.

### Bounded, and one cluster cannot break the answer
4. **Every cluster is asked in its own thread with its own time limit** (`fleet/clusters.py`):
   8 clusters at a time, 10 seconds for a search, 12 for the inventory, each request 3 seconds to
   connect and 8 to read. A cluster that has no client, raises or runs out of time becomes a row
   that says why. The answer is always 200 with what was found.
5. **Search reads names only**: `PartialObjectMetadataList` for a fixed list of 18 kinds, at most
   5,000 objects per kind, 100 results per cluster and 200 in all. A cut is said (`truncated`, or
   the cluster is `partial`). Custom resources are not searched: finding their kinds costs a
   discovery call per API group per cluster.
6. **A list is read once for all searches of the same moment** and kept for 20 seconds; a list
   that failed is not asked again for 5. Every letter typed is a search, and the clusters must not
   feel it. The cache holds what the path holds, never what a user may see: access is applied by
   which paths are asked.
7. **A kind a cluster refuses or does not serve is skipped**, unless it refuses every kind: then
   the cluster is reported as not readable.

### Access
8. **Search follows the caller's namespaces per cluster.** Whole-cluster readers get one list per
   kind. Someone limited to some namespaces gets one list per kind and namespace, and no
   cluster-wide kinds. A namespace filter the caller may not read in a cluster leaves that cluster
   out.
9. **Nodes and add-ons need read access to the whole cluster**: add-ons live in system namespaces.
   Other members get the cluster's row and version, marked as limited, and no cluster is asked for
   them.
10. **Compare checks `read` on the namespace in both clusters** before anything is read.

### Secrets
11. **A Secret is only ever a name.** Search lists Secrets as metadata like every kind. Compare
    lists them as metadata and reports whether the name exists on both sides; it has no way to say
    their content differs, and says so in the docs. Helm's release records are left out of both
    sides, as Secrets and as ConfigMaps (a label selector keeps them from being read at all).
12. **Values that may be secret are compared and not shown.** Pod templates go through
    `changes/spec.flatten`, which already masks environment values and fingerprints what it
    masks. ConfigMap keys are compared by `settings/crypto.fingerprint`; a value is shown only
    when it is one line, at most 120 characters and redaction leaves it unchanged.

### Inventory
13. **An add-on is recognised by the image a workload runs**, matched at the end of the image's
    repository, never by a name alone. The version is the image tag when it reads as a version;
    `latest` or a digest is "version not known". Where an add-on's own version differs from its
    image (Flux, Gateway API) a label or annotation is used, and without it the component is named.
14. **Three answers, never a guess**: found, **not found** (the workloads were read and none
    matches), **not known** (a list failed, so absence proves nothing).
15. **It is cheap**: per cluster six requests at once. Nodes and the three workload kinds come as
    Table answers, where the server prints the images, with metadata only. No pod, Secret or
    ConfigMap is read. Kept for a minute; Refresh reads again.
16. **Where a cluster runs** comes from what it says: the version string (`-gke.`, `-eks-`,
    `+k3s`), node labels a managed service sets, then the node's provider id. Otherwise not known.
17. **Workload health is not part of the answer.** The page reads it from the existing health
    route per cluster, so the numbers are the same as everywhere else.

### Compare
18. **Only what someone set takes part**: chosen fields per kind, not a diff of the whole object.
    Status, managed fields, ids and timestamps are never read into the comparison, and labels and
    annotations that controllers and tools write are dropped by name.
19. **A namespace, or one workload with what it reads.** For a workload, the ConfigMaps and Secrets
    named by either side's pod template are fetched on both sides, so a Secret only staging mounts
    shows as missing in production.
20. **A kind that cannot be read on one side is left out and named in a note**, never reported as
    missing. Only a cluster that answers nothing fails the comparison (502).
21. **The right side may be another namespace**, or another namespace of the same cluster.

## Consequences
- No database change. Nothing to back up, migrate or delete with a cluster.
- A search costs up to 18 list requests per cluster (more for members: per namespace), softened by
  the 20-second cache. On a very large fleet this is slower than an index would be; an index can be
  added behind the same route if that day comes.
- The add-on list is a table in the code (`fleet/inventory.RULES`). A new add-on is one line and a
  test. Add-ons that run outside the cluster, or under a renamed private image, are not seen.
- Two Secrets with the same name and different content compare as the same. Fingerprinting them
  would mean reading Secret values, which KubeiQ does not do.
- Roll-up reports across clusters (the Pro part of the plan) are not built.
- `changes/spec.diff` takes a `limit`, because a comparison lists every difference where a change
  shows the first twelve.

## Amended 2026-12-31
After a security review, so that one person cannot keep the fleet pages, or every other read of a
cluster, waiting:

- **Fleet questions wait in 16 threads of their own**, not in the pool every other cluster read
  uses. A cluster's time limit counts from when it was asked, a wait for a thread included.
- **Two questions per person run at a time, six more wait, the next is refused** (429). Search,
  inventory and compare count together.
- **`fresh=true` reads again six times a minute per person** (inventory and a cluster's health).
  Past that the cached answer is given, which is at most a minute old for inventory and 20 seconds
  for health.
- Compare shows a short ConfigMap value that does not look secret to anyone who may read the
  namespace. That was checked against Cluster Manager, which shows such a person the whole
  ConfigMap, so compare shows them nothing they could not open there.

## Amended 2026-12-31 (third review round)
- **One person holds at most 6 of the 16 fleet threads.** Two questions of eight clusters each
  were all sixteen, so one person could still keep everyone else waiting. `fleet.clusters.turn`
  marks whose question a task answers and `in_thread` counts against that person's share
  (`THREADS_EACH`). A place is given back when the thread ends, not when the question gave up
  on it. Reads past the share wait, and the wait counts in the cluster's time limit, so with
  slow clusters the seventh and eighth of one question can be reported as "Did not answer in
  time". Three people asking at once can still fill the threads: a known limit.
