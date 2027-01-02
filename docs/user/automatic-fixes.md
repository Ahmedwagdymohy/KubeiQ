# Automatic Fixes

*Preview: new, and tried on a test cluster only. It may still change.*

KubeiQ can apply some of Cluster Doctor's fixes without a click. It is off by default. An admin
chooses, per project, which kinds of fix may run, and whether KubeiQ applies them or asks an editor
first. Every fix is checked by the same rules that found the problem, and put back if they do not
confirm that it worked.

Only fixes that a rule knows exactly can run this way. Nothing an AI model suggests ever does, and
it works the same with no AI model configured. The decision record is
[ADR 0070](../adr/0070-automatic-fixes.md).

## What Can Run on Its Own

| Kind | When |
|------|------|
| Probe port | A readiness or liveness probe checks a port that refuses the connection, and the container declares one other port |
| Memory limit | A container is killed at its memory limit. The limit is doubled, up to a ceiling (see Limits) |
| Service selector | A Service selects no pods because one label value is wrong |
| Autoscaler target | An autoscaler points at a workload that is not there |
| Ingress backend | An Ingress sends traffic to a Service that is not there |

A fix that needs a value or a judgement from a person never runs on its own:

- **An image tag.** Cluster Doctor can suggest the tag another pod runs, and says where it saw
  it. Which version should run is a person's decision: a tag taken from another pod could be an
  old or a debug build, and anyone who may create a pod could plant one.
- A CPU or memory **request**. Setting one changes where pods fit and how an autoscaler counts.
- A probe whose port **answers** (a 404, a timeout). The ports a container declares are a note
  in its spec, so a port that is not declared may still be the right one.
- A missing environment variable.

Restart, roll back and scale are not automatic fixes either: use Cluster Manager.

## Turn It On

Three things must be on. Each is recorded in **Activity** with who changed it.

1. **Settings › Cluster Changes**: switch **Changes are on**. Automatic fixes are cluster changes
   and pass the same checks. See [Cluster Changes](cluster-changes.md).
2. On the same page, under **Automatic Fixes**, switch **Automatic fixes are on**.
3. For each project, choose per kind of fix:
   - **Off**: a person applies it in Cluster Doctor, as before.
   - **Ask first**: KubeiQ prepares the fix and waits for an editor to approve it.
   - **Apply**: KubeiQ applies it.
   - **Also on production**: without this, nothing runs on a cluster labelled `production`.

Watch must be on too (**Settings › Notifications**): it finds the problems.

Start with **Ask first** on one project. Move a kind to **Apply** when its requests have been
approved a few times without surprises.

## What Happens in One Fix

1. Watch finds a problem and its rule gives a complete fix.
2. KubeiQ scans the namespace again, with the rules only. If the problem is gone, it stops.
3. If the fix it would make now is not exactly the one it stored (and, with **Ask first**, the
   one that was approved), it stops. A yes is for the change that was shown, nothing else.
4. It checks what the change would touch (below) and stops if a person should decide.
5. It reviews the change with a dry run in the cluster and applies it, as the account
   `kubeiq-autofix`. That account can fix in that one namespace and nothing else.
6. For up to three minutes it watches the rollout and runs the rules again.
7. **Fixed**: the change stays. Anything else, including "not known yet": the previous values are
   put back.

Each step is in **Activity** and is sent to the cluster's notification channels. The scan made in
step 2 is kept as an investigation, so the evidence can be read in Cluster Doctor: **See the
evidence** next to each result in Settings.

## When KubeiQ Does Not Fix

It leaves the fix to a person when:

- Helm, Argo CD or Flux manages the object. The change belongs in Git. KubeiQ knows this from
  the marks those tools leave on an object. A pipeline that runs a plain `kubectl apply` leaves
  none KubeiQ can tell from a person's, so such an object can be fixed, and the pipeline's next
  run puts the old value back. Leave those namespaces out of the projects you allow fixes in,
  or use **Ask first** there.
- The namespace is a system namespace (`kube-system` and other `kube-` namespaces).
- The workload is a DaemonSet, is paused, uses `OnDelete` or a partition, is scaled to zero, or
  has more than 20 replicas.
- The rollout would stop every pod first (`Recreate`) while some still serve.
- A Service still reaches ready pods, or an Ingress's old Service exists again.
- An autoscaler would resize its new target at once, or that target already has an autoscaler.
- A pod that shows the problem is not owned by the workload. KubeiQ follows the owner references
  by uid (pod, ReplicaSet, Deployment), so a pod that only carries the workload's labels cannot
  steer a fix onto it. This is checked before anything else: such a pod gets no request, no
  message, and does not use up the workload's try of the day. Nothing is recorded for it.
- A memory limit would go above its ceiling (see Limits).
- The object kept changing while KubeiQ was checking it. A workload that keeps crashing changes
  all the time, so KubeiQ checks again, up to three times. If it still cannot, the result says
  **Will look again**: nothing was changed, and the next scan may try (three times a day).
- The namespace is also in another project that does not allow this kind of fix. When projects
  overlap, the most careful one wins.
- The project is paused.
- The cluster is labelled `production` and **Also on production** is off for that kind.

The reason is recorded and the fix stays available in Cluster Doctor.

## Approving a Request

With **Ask first**, a request appears at the top of **Cluster Doctor** for everyone who can see
that namespace. Editors of the namespace see **Approve** and **Reject**. On a production cluster
the approver types the cluster's name. A request nobody answers expires after an hour (the time
can be changed), and nothing is applied.

API tokens and MCP clients cannot approve.

## Limits and Stopping

| Limit | Default |
|-------|---------|
| Automatic fixes per cluster per hour | 3 |
| Automatic fixes per hour, all clusters | 10 |
| Tries for the same problem on the same workload | 1 in 24 hours |
| A memory limit, compared with the limit KubeiQ first found on that container | at most 4 times |
| A memory limit, whatever it was | at most 8192 Mi (8 Gi) |

The first step for a small limit is always allowed: a container with 16 Mi is raised to 256 Mi,
the smallest step KubeiQ makes, and not further.

Both memory ceilings are set in **Settings › Cluster Changes**. Doubling has no end of its own: a
leak would be fed until the node is full. At the ceiling KubeiQ stops and says that a person
should look at why the container needs so much.

- **Stop All Automatic Fixes** turns the switch off at once and rejects every waiting request. A
  fix that was already applied is still checked and, if needed, put back.
- KubeiQ pauses a project by itself when two fixes there were put back within a day, or when one
  could not be put back. An admin resumes it in Settings after looking at what happened.
- To forbid automatic fixes for an install whatever Settings say, set `KUBEIQ_AUTOFIX=false`.

## Known Limits

Automatic fixes are a Preview.

- The owner check is for workloads. A Service selector, an Ingress backend and an autoscaler
  target are fixed from the object itself and from what it points at: KubeiQ checks that the
  Service or Ingress reaches no ready pod now and that the new target exists, and cannot tie
  the finding to pods by uid. Use **Ask first** for these kinds where others can create
  objects in the namespace.
- The hourly limits hold within one copy of KubeiQ. Two copies deciding at the same instant
  could pass a limit by one.
- An object a pipeline applies with plain `kubectl apply` is not recognised as managed (see
  above).

## How Often Is It Wrong?

Settings shows the last 30 days: how many fixes were applied, kept and put back. That is your own
revert rate, from your own clusters.

## What Can Go Wrong

| What you see | Why | What to do |
|--------------|-----|------------|
| A fix was put back although it looked right | The rollout took longer than three minutes, so KubeiQ could not confirm it | Apply it yourself in Cluster Doctor; a person is not bound by the three minutes |
| **Needs a look** | The fix did not work and something changed the object before KubeiQ could put it back | Open the workload. The project is paused until an admin resumes it |
| Nothing ever runs | One of the three switches is off, Watch is off, or no kind is allowed in the project that holds the namespace | Check **Settings › Cluster Changes** |
| A request ended as "the problem was no longer there" after you approved it | The rules proposed a different change than the one you saw | Wait for the next scan: it asks again for the new change |
| "The cluster refused" in Activity | KubeiQ's account in the cluster lacks the changes role | Apply the changes role: see [Cluster Changes](cluster-changes.md) |
