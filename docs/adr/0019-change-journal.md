# 0019 — What Changed: the cluster's own memory plus a small change journal

- **Status:** Accepted
- **Date:** 2026-12-25

## Context
Most incidents follow a change. Cluster Doctor says what is broken and why; it did not say "it broke
4 minutes after the image went from 1.4.2 to 1.5.0", nor how to go back. We want that for every
incident, without an observability stack, without hammering API servers and without keeping secrets.

There are two places to learn what changed:

- **The cluster still remembers some of it**: ReplicaSets and ControllerRevisions hold the earlier pod
  templates, `managedFields` say when and with which tool an object was last written, `kubectl apply`
  leaves the last applied values on the object, events cover about an hour. This works on the first
  scan, but it forgets: no earlier ConfigMap values, no earlier replica counts, no removed nodes.
- **A history of our own** remembers those, but only from the day KubeiQ was connected.

For our own history we looked at three designs: permanent watches on every kind (one open connection
per kind and cluster, a relist after every restart, a missed change whenever KubeiQ is down), storing
full objects per scan (simple, but large, and it copies ConfigMap and env values into our database),
and comparing fingerprints on Watch's schedule.

## Decision
1. **Both sources, merged.** `kubeiq/changes/cluster.py` reads the cluster's memory, only for
   incidents that were found (at most 30 per scan, four at a time). `kubeiq/changes/journal.py` keeps
   our history. When both hold the same change, the cluster gives the time and the way back, the
   journal gives the ConfigMap keys and the earlier replica count.
2. **The journal rides on Watch.** Watch already lists workloads, nodes and autoscalers. The journal
   compares that scan with the last one and adds one request: a metadata-only list of ConfigMaps. An
   object is looked at only when its version moved (`metadata.generation` for workloads,
   `resourceVersion` for ConfigMaps), and only ConfigMaps a workload uses are ever read, 50 per scan.
   Everything Kubernetes-side runs in a worker thread.
3. **Fingerprints, not values.** `change_states` holds one row per object: the pod template flattened
   to fields, with redacted text for what may be shown and a keyed fingerprint (HMAC with KubeiQ's
   encryption key) for what may not. ConfigMaps are a fingerprint per key. A plain hash would let a
   reader of the database guess short values. A new encryption key starts the journal over.
4. **What counts as a change:** the pod template (image, command, env, resources, probes, volumes,
   placement, labels), replicas, ConfigMap keys, a node that joined, left or was cordoned. Status,
   resourceVersion, controller labels and replicas set by an autoscaler do not. When the autoscalers
   cannot be read, replica changes are not recorded at all.
5. **Dated honestly.** A change gets the time Kubernetes recorded for the write. When there is none
   it is "between" the two scans, and no gap is computed from it.
6. **Correlated honestly.** Changes from the 24 hours before the incident started, most likely first,
   at most five. The start comes from the evidence (first event, first crash, Ready condition), not
   from when KubeiQ noticed. "Broke N minutes after ..." is said only when all of this holds: the time
   is exact and within an hour, this kind of change can cause this kind of problem, the failing pods
   run or read what changed, and something shows the workload was healthy before. Otherwise the change
   is listed with its time. Nothing found means nothing is shown. The confidence score is not raised
   by a change: coming first is not proof.
7. **Complete ways back.** `kubectl rollout undo --to-revision=N` with the revision number read from
   the cluster; for a StatefulSet also deleting the pod that never became ready, which its controller
   waits for; `kubectl scale` with the earlier count; `kubectl uncordon`. A ConfigMap goes back with
   `kubectl apply view-last-applied` when that holds the values from before the edit; otherwise the
   command opens it for editing and the note names the keys, because KubeiQ does not have the values.
8. **Who.** The KubeiQ user from the audit log, when the object was written by KubeiQ within seconds of
   the audit record. Otherwise the tool from `managedFields` (kubectl, Helm, Argo CD, Flux).
9. **Access.** Every change carries its namespace; none means a cluster-wide object. A scan of one
   namespace holds no change from outside it, so whoever may open the investigation may read all of it.
   Watch scans whole clusters, so `GET /incidents` filters each change by the reader's access, and a
   model working for Watch reads only the changes of the incident's own namespace.
10. **Bounded.** 3,000 objects and 2,000 entries per cluster, 20 entries per object,
    `KUBEIQ_CHANGE_JOURNAL_DAYS` of history (14 by default). `0` turns the journal off and deletes it;
    the cluster's own memory still works. Clusters that are no longer watched are dropped.

## Consequences
- Works on the first scan and gets better with time. Restarts lose nothing: a change made while KubeiQ
  was down is found at the next scan, dated by the write.
- Several edits between two scans appear as one in the journal. Deployments show each revision.
- The read-only role gains `controllerrevisions`. Clusters connected before this keep working; there,
  StatefulSet and DaemonSet changes come from the journal only, until the role is applied again.
- A workload seen for the first time has no "before", so its first rollout is never blamed.
- Changes to Services, Ingresses, NetworkPolicies, Secrets and custom resources are not followed yet.
  Secrets would need list access the role deliberately lacks. Helm releases and Git commits can be
  added later as details of a rollout.
