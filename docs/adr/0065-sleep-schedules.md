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
   not labelled production. Turning cluster changes off pauses every schedule at once, waking
   included: the switch means no changes.
3. **Never on a cluster labelled production.** A schedule cannot be set there, and one set before
   the label was added stops putting anything to sleep. There is no override. Namespaces that run
   the cluster (`kube-system`, anything ending in `-system`) cannot have a schedule, and neither
   can the namespace KubeiQ runs in: asleep, it could not wake anything.
4. **What sleeps:** Deployments and StatefulSets, by setting `replicas` to 0. Not DaemonSets, not
   CronJobs or Jobs, not bare pods.
5. **What is left running, with the reason shown:**
   - a workload annotated `kubeiq.io/sleep: "never"` (its owner opts out),
   - a workload Argo CD or Flux manages: they would start it again, and KubeiQ does not fight
     another writer.
6. **Nothing is forgotten.** The replicas to give back are kept in KubeiQ's database and written
   on the workload (`kubeiq.io/sleep-replicas`), so a namespace can be woken with `kubectl scale`
   when KubeiQ is gone.
7. **Waking gives back only what is still at zero.** A workload somebody started by hand during
   the night, or deleted, is left as it is. One that cannot be woken stays on the list and is
   tried again every minute, and the schedule says why.
8. **Wake Now** wakes a namespace and holds it awake for some hours, whatever the schedule says.
   Turning a schedule off, or removing it, wakes the namespace first; a schedule is not removed
   while something it scaled down is still at zero.
9. **Every write is bound to the object as it was read** (uid and version), like every other
   change KubeiQ makes.
10. **Savings are an estimate:** what the namespace cost an hour as it fell asleep, for the hours
    asleep. It is capacity freed, and the bill falls when the cluster autoscaler removes the
    emptied nodes. The page says so.

## Consequences
- The loop runs in the API process every minute, so a schedule is followed to the minute, not to
  the second. With several API replicas each would act; writes are bound to the object's version,
  so the second is refused.
- A HorizontalPodAutoscaler stops adjusting a workload at zero replicas and resumes when the
  replicas return, so the two do not fight. KEDA can scale a workload up from zero by itself;
  such a workload should be marked `kubeiq.io/sleep: "never"`.
- A workload deployed into a sleeping namespace runs until the next sleep time.
- Workloads behind GitOps are not put to sleep. Doing that well means changing Git, which belongs
  with the planned pull-request flow.
- If KubeiQ is down at wake time the namespace stays asleep until KubeiQ is back, or somebody
  runs `kubectl scale` with the number in the annotation.
