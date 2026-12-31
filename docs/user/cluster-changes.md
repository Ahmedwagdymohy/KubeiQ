# Cluster Changes

KubeiQ is read-only by default. Cluster Manager can also scale, restart, edit and delete
resources, and Cluster Doctor can apply some of its own fixes, but only after an admin turns that
on, only for admins, project editors and people with a role that allows it, with a confirmation in
the app and a record of every attempt.

Nothing changes a cluster on its own unless an admin allows it, kind by kind: see
[Automatic Fixes](automatic-fixes.md), which is off by default. Cluster Map, the assistant and API
tokens never change anything, with or without this switch, and Cluster Doctor otherwise changes
something only when you review and apply it.

## What Has to Be True

A change goes through only when all of these hold:

| Check | Where it is set |
|-------|-----------------|
| Cluster changes are on | **Settings › Cluster Changes** |
| The user is an admin, an editor of a project that covers that cluster and namespace, or has a [custom role](users-and-projects.md#custom-roles) there that allows this change | **Settings › Projects** |
| For nodes and other cluster-wide objects: that project covers every namespace | **Settings › Projects** |
| The user confirmed it in the app | Asked on every change |
| On a production cluster, the user typed the cluster's name | The `production` label on the cluster |
| The credentials KubeiQ uses in the cluster allow it | The changes role, below |

Viewers can never make a change.

## Turn Changes On

1. Open **Settings › Cluster Changes** (admins only).
2. Switch **Changes are off (read-only)** on. It now reads **Changes are on**.
3. Give KubeiQ's service account the permission in each cluster where changes should work. The
   page shows the command:

   ```bash
   kubectl apply -f https://raw.githubusercontent.com/Ahmedwagdymohy/KubeiQ/main/deploy/rbac/kubeiq-changes.yaml
   ```

   For a new cluster, add `--changes` to the connect command instead. See
   [Connect Clusters](connect-clusters.md).

Turning the switch on or off is itself recorded in **Activity**.

The switch is one setting for the whole install. To allow changes on some clusters only, apply
the changes role only there: without it the cluster refuses the change.

## The Changes Role

[`deploy/rbac/kubeiq-changes.yaml`](../../deploy/rbac/kubeiq-changes.yaml) is a second
ClusterRole, `kubeiq-changes`, bound to the same `kubeiq` ServiceAccount. It grants:

- create, update, patch and delete on Deployments, StatefulSets, DaemonSets, ReplicaSets, Pods,
  Services, ConfigMaps, PersistentVolumeClaims, ServiceAccounts, Ingresses, NetworkPolicies,
  HorizontalPodAutoscalers, Jobs and CronJobs
- patch on the scale of Deployments, StatefulSets and ReplicaSets
- patch on nodes (cordon and uncordon)
- create on pod evictions (drain)
- create and get on `pods/exec` (the terminal and files)

It does not grant access to Secrets. To take the permission away again:

```bash
kubectl delete clusterrolebinding kubeiq-changes
kubectl delete clusterrole kubeiq-changes
```

## What Can Be Changed

| Action | On |
|--------|----|
| Scale | Deployments, StatefulSets, ReplicaSets |
| Restart | Deployments, StatefulSets, DaemonSets |
| Delete | Any object the role allows |
| Cordon, uncordon, drain | Nodes. Drain cordons the node and evicts its pods through the eviction API, which respects disruption budgets. DaemonSet and static pods are skipped |
| Run now | CronJobs |
| Suspend, resume | CronJobs and Jobs |
| Edit YAML, create from YAML | KubeiQ shows a diff of what the API server would store (a dry run) before you apply |
| Terminal, files | A shell in a container, browsing its files and downloading one |

## Apply a Fix from Cluster Doctor

For the fixes KubeiQ knows exactly, an issue in Cluster Doctor has a **Review Fix** button under its
command.

1. **Review Fix** asks the cluster to try the change without saving it, and shows what would change
   in the live object. When KubeiQ cannot know a value, such as a connection string, it asks for it
   first. A tag that [registry lookup](reference-detectors.md#registry-lookup) found is filled in there:
   check that it is the version you want.
2. **Apply Fix** makes exactly that change. On a production cluster, type the cluster's name first.
3. KubeiQ watches the rollout for up to three minutes, runs the same checks again and says
   **Fixed: the problem is gone**, **The problem is still there** or **Not known yet**, with the
   reason. **Check Again** looks once more.
4. **Undo** puts the previous values back, for 24 hours. If someone changed the same field since,
   KubeiQ leaves it alone.

| Fix | On |
|-----|----|
| Image tag that does not exist | Deployments, StatefulSets, DaemonSets |
| Missing environment variable | The same. Not for names such as `DB_PASSWORD`: those belong in a Secret |
| Memory limit too low, CPU or memory request too high or missing | The same |
| Probe on the wrong port | The same |
| Selector that matches no pods | Services |
| Target that does not exist | HorizontalPodAutoscalers |
| Backend Service that does not exist | Ingresses |

Every other fix stays a command to copy: anything that involves Secrets, access rules, quotas or
cluster-wide objects, or that creates, deletes or re-creates an object.

- A value you type is stored as **plain text in the workload**, where anyone who can read the
  workload sees it. KubeiQ hides it in the review and never writes it to the activity log.
- If the object is managed by **Helm, Argo CD or Flux**, the review says so. Make the change there
  too, or it will be reverted or overwritten.
- A review is valid for ten minutes, for you only, and only while the object stays as it was.

## Confirmation

Every change asks first. Deleting an object asks you to type its name; an admin can relax that
under **Settings › General** with **Type the name to delete**, except on production clusters,
where it is always on.

### What a Change Affects

The confirmation of a delete, drain, scale or restart also shows what depends on the object:

- Services, Ingresses and Gateway API routes that send traffic to it
- Pods that stop, move or do not come back, and DaemonSet pods that stay
- PodDisruptionBudgets that hold a drain back
- An autoscaler that will undo a scale
- Volume claims, and whether their data stays

It informs and never blocks. If the cluster is slow or does not answer, KubeiQ says it could not
check and you can still continue. Objects in namespaces you have no access to are counted, not
named. KubeiQ reads this from the cluster when the confirmation opens, up to 500 pods and 1,000
objects of each kind, and says so when there is more. It cannot see what calls the object from
outside the cluster, or an application that reaches it by a name in its own settings.

For kinds KubeiQ has no rules for (most custom resources) it says so.

## Production Clusters

Label a cluster `production` under **Settings › Clusters › Edit › General › Labels**. Every
change on it then asks for the cluster's name to be typed, and the API refuses the change
without it: `<name> is a production cluster. Type its name to confirm this change`.

## The Terminal and Files

Both use `pods/exec` in the cluster, so they follow the same rules as any other change: the
switch on, an admin, an editor or a role that allows it, and the changes role.

- **Terminal** opens a shell in a container: `bash`, else `ash`, else `sh`. For an image with no
  shell, KubeiQ shows the `kubectl debug` command to use instead.
- **Files** lists a container's files and downloads one, up to 10 MB.
- Every terminal session, file listing and download is recorded in **Activity** with the user,
  cluster, namespace and pod.

Port-forward is not part of KubeiQ.

## The Activity Log

**Settings › Activity** lists every attempt, newest first: who, what, which cluster and
namespace, and the result. Attempts that were refused are recorded too and marked **Refused**
with the reason. Filter by action (**Cluster changes**, **Terminals**, **Sign-ins**,
**Settings**, **Users**, **Projects**), user, cluster and text, and open an entry for its
details.

Viewing and searching the log is in the free core. For export, retention and the live stream, see
[Activity Log](activity-log.md).

## What Can Go Wrong

| Message | Cause and fix |
|---------|---------------|
| `Cluster changes are turned off. An admin can turn them on in Settings` | The switch is off |
| `Your projects do not allow you to ... here` | The user is a viewer, their custom role does not allow it, or no project of theirs covers that cluster and namespace |
| `Access denied. The user or service account lacks permission` | KubeiQ may make the change, but its credentials in the cluster may not. Apply the changes role |
| `... is a production cluster. Type its name to confirm this change` | Type the cluster's name as shown in KubeiQ |
| `The object changed after your review, so nothing was applied. Review it again` | Something wrote the object between your review and **Apply Fix**. Press **Review Again** |
| `This was changed after the diagnosis. Investigate again to get a current fix` | The field no longer holds what Cluster Doctor saw |
| `An admission policy in the cluster refused this change` | A webhook or policy does not allow it. The message says which |
| A change was applied and then reverted | Something in the cluster owns that field, for example an autoscaler setting replicas. After an edit KubeiQ checks for this and says which fields were set back |
