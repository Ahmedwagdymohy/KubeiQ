# Automatic Fixes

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
| Probe port | A readiness or liveness probe checks a port the container does not listen on |
| Memory or CPU amount | A container is killed at its memory limit, or a request makes it unschedulable |
| Service selector | A Service selects no pods because one label value is wrong |
| Autoscaler target | An autoscaler points at a workload that is not there |
| Ingress backend | An Ingress sends traffic to a Service that is not there |
| Image tag | A pod cannot pull its image, and the other pods of the workload run a tag that works |

A fix that needs a value from a person (a missing environment variable, an image tag that is only
a suggestion) never runs on its own. Restart, roll back and scale are not automatic fixes: use
Cluster Manager.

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
3. It checks what the change would touch (below) and stops if a person should decide.
4. It reviews the change with a dry run in the cluster and applies it, as the account
   `kubeiq-autofix`. That account can fix in that one namespace and nothing else.
5. For up to three minutes it watches the rollout and runs the rules again.
6. **Fixed**: the change stays. Anything else, including "not known yet": the previous values are
   put back.

Each step is in **Activity** and is sent to the cluster's notification channels. The scan made in
step 2 is kept as an investigation, so the evidence can be read in Cluster Doctor: **See the
evidence** next to each result in Settings.

## When KubeiQ Does Not Fix

It leaves the fix to a person when:

- Helm, Argo CD or Flux manages the object. The change belongs in Git.
- The namespace is a system namespace (`kube-system` and other `kube-` namespaces).
- The workload is a DaemonSet, is paused, uses `OnDelete` or a partition, is scaled to zero, or
  has more than 20 replicas.
- The rollout would stop every pod first (`Recreate`) while some still serve.
- A Service still reaches ready pods, or an Ingress's old Service exists again.
- An autoscaler would resize its new target at once, or that target already has an autoscaler.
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

- **Stop All Automatic Fixes** turns the switch off at once and rejects every waiting request. A
  fix that was already applied is still checked and, if needed, put back.
- KubeiQ pauses a project by itself when two fixes there were put back within a day, or when one
  could not be put back. An admin resumes it in Settings after looking at what happened.
- To forbid automatic fixes for an install whatever Settings say, set `KUBEIQ_AUTOFIX=false`.

## How Often Is It Wrong?

Settings shows the last 30 days: how many fixes were applied, kept and put back. That is your own
revert rate, from your own clusters.

## What Can Go Wrong

| What you see | Why | What to do |
|--------------|-----|------------|
| A fix was put back although it looked right | The rollout took longer than three minutes, so KubeiQ could not confirm it | Apply it yourself in Cluster Doctor; a person is not bound by the three minutes |
| **Needs a look** | The fix did not work and something changed the object before KubeiQ could put it back | Open the workload. The project is paused until an admin resumes it |
| Nothing ever runs | One of the three switches is off, Watch is off, or no kind is allowed in the project that holds the namespace | Check **Settings › Cluster Changes** |
| "The cluster refused" in Activity | KubeiQ's account in the cluster lacks the changes role | Apply the changes role: see [Cluster Changes](cluster-changes.md) |
