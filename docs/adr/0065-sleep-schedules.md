# 0065 — Sleep schedules: namespaces that are not production scale to zero outside their hours

- **Status:** Accepted
- **Date:** 2026-12-31
- **Extends:** ADR 0009 (cluster changes), ADR 0060 (Cluster Cost)

## Context
Development, staging and preview namespaces run all week and are used a third of it. Scaling
them to zero at night and at weekends is the largest saving that needs no judgement about how a
workload behaves. The paid tools do it with an agent that holds write access all the time.

This is the first change KubeiQ makes with nobody at the screen. ADR 0009 says a change is
confirmed by a person, so the rule for an unattended one has to be written down.

## Decision
1. **A schedule is the confirmation.** A person with the `scale` permission in a namespace sets
   the hours it is awake (days, from, to, time zone) through the one gate for changes
   (`auth/changes.allow_change`). That is recorded with their name. KubeiQ then follows the
   schedule, and every sleep and wake is in the activity log as done by "KubeiQ", naming who set
   the schedule.
2. **Before every action KubeiQ looks again.** Cluster changes are still on, and the cluster is
   not labelled production. With cluster changes off KubeiQ writes nothing, waking included: the
   switch means no changes. So that nothing is stranded at zero, **the switch does not go off
   over a sleeping namespace**: turning cluster changes off, and removing a cluster, first shows
   what KubeiQ holds and wakes it as part of the same confirmed action. If a namespace cannot
   be woken, the switch stays on (the cluster stays) and the answer names what is still at zero
   with the `kubectl scale` commands, from KubeiQ's record, that restore it; an admin may go on
   anyway, and the commands go to the activity log. **The release cannot be undone by the
   clock:** before it wakes anything, KubeiQ holds every schedule of those clusters awake for
   30 minutes (the same hold as Wake Now, committed first and honoured by the loop under the
   schedule's lease), so a schedule that is due is not put back to sleep between the wake and
   the switch going off. Then it asks again what is held and refuses if there is anything. A
   refused or abandoned turn-off therefore leaves those namespaces awake for half an hour.
   Running KubeiQ without Cluster Cost
   (`KUBEIQ_PRODUCTS`) while something is held logs those commands as a warning at every start.
3. **Never on a cluster labelled production.** A schedule cannot be set there, and one set before
   the label was added stops putting anything to sleep. There is no override. Namespaces that run
   the cluster (`kube-system`, anything ending in `-system`) cannot have a schedule, and neither
   can the namespaces KubeiQ, its agent (`kubeiq-agent`) and its node checks run in: asleep, they
   could not wake anything. A workload that carries the agent's labels is left running in
   whatever namespace it is, checked where the scaling happens and not only where a schedule is
   made.
4. **What sleeps:** Deployments and StatefulSets, by setting `replicas` to 0. Not DaemonSets, not
   CronJobs or Jobs, not bare pods.
5. **What is left running, with the reason shown:**
   - a workload annotated `kubeiq.io/sleep: "never"` (its owner opts out),
   - a workload Argo CD or Flux manages: they would start it again, and KubeiQ does not fight
     another writer.
6. **Nothing is forgotten: the record comes first.** Each workload's replica count is written to
   KubeiQ's database, and committed, *before* that workload is scaled, one workload at a time.
   Whatever fails in between (the API server, the network, KubeiQ itself), the record lists
   everything KubeiQ may have touched. A sleep that was cut short is finished by the next round,
   and waking gives back everything on the record. The count is also written on the workload
   (`kubeiq.io/sleep-replicas`) as a note for people with `kubectl` when KubeiQ is gone.
   **KubeiQ never reads that note back**: anyone in the namespace can write it, so it neither
   changes a count nor makes KubeiQ adopt a workload.
7. **Waking gives back only what is still at zero, and only to the same object** (by uid). A
   workload somebody started by hand during the night, deleted, or deleted and made again under
   the same name, is left as it is. One that cannot be woken stays on the list and is tried
   again every minute; the schedule says why, and a notification goes out. That one needs a
   person, so its rule (`cost.stuck`) is on by default. The first time a schedule puts its
   namespace to sleep is told only when `cost.sleep` is turned on.
8. **Wake Now** wakes a namespace and holds it awake for some hours, whatever the schedule says.
   Turning a schedule off, or removing it, wakes the namespace first; a schedule is not removed
   while something it scaled down is still at zero. **The page confirms before a schedule
   changes anything** (ADR 0009): setting one, changing its hours and turning it on show what
   would be scaled to zero and when, read from the cluster at that moment; turning one off and
   removing one show what is woken.
9. **Every write is bound to the object as it was read** (uid and version), like every other
   change KubeiQ makes.
10. **Savings are an estimate, and the low one:** what the pods of the workloads KubeiQ actually
    scaled down cost an hour as they fell asleep, for the hours KubeiQ saw them asleep. It looks
    once an hour and when it wakes them, and counts a workload only when it finds it still at
    zero, the same object it scaled; one that somebody started is counted nothing. A look
    counts two hours at most, so time KubeiQ was down is not claimed, and with cluster changes
    off (forced off over a sleeping namespace included) it does not look or count at all. Not the namespace's whole
    bill: its volumes and load balancers cost the same all night, and what was left running was
    not put to sleep. A right-sizing saving is not counted for the same hours (ADR 0063). It is
    capacity freed, and the bill falls when the cluster autoscaler removes the emptied nodes.
    The page says so.

11. **Asleep is not broken.** The rules know a workload KubeiQ holds at zero by its note, and say
   nothing about its Services. A workload somebody else scaled to zero is named as the reason its
   Service has no pods; it is never called a wrong selector.

## Consequences
- The loop runs in the API process every minute, so a schedule is followed to the minute, not to
  the second. **Several API replicas are safe**: a lease in the database (`cost_leases`, ADR
  0063) lets one replica run the loop, and a lease per schedule keeps the loop and a person's
  request (Wake Now, a removal) from acting on the same schedule at once. A lease is renewed
  while its work goes on, so a namespace of many workloads on a slow cluster does not lose
  it halfway. An earlier version of
  this record relied on the object's version alone; two replicas could each read a workload
  already at zero and overwrite the record of what to give back.
- A HorizontalPodAutoscaler stops adjusting a workload at zero replicas and resumes when the
  replicas return, so the two do not fight. KEDA can scale a workload up from zero by itself;
  such a workload should be marked `kubeiq.io/sleep: "never"`.
- A workload deployed into a sleeping namespace runs until the next sleep time.
- Workloads behind GitOps are not put to sleep. Doing that well means changing Git, which belongs
  with the planned pull-request flow.
- If KubeiQ is down at wake time the namespace stays asleep until KubeiQ is back, or somebody
  runs `kubectl scale` with the number in the annotation.
- Removing a cluster by a path that cannot ask first (a cloud account's scope shrinks) still
  writes the restore commands to the activity log and the server log before the record goes.
