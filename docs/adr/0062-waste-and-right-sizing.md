# 0062 — Waste detectors and right-sizing: fixed rules, with the evidence shown

- **Status:** Accepted
- **Date:** 2026-12-31
- **Extends:** ADR 0060 (Cluster Cost), ADR 0005 (rules first), ADR 0015 (usage history)

## Context
A cost page that only says what things cost changes nothing. People act when they see one number
(what could be saved), a short list of the things behind it, and a reason to believe each one. The
tools that recommend requests either hide how they got there or ask for Prometheus first. The ones
that apply changes blindly have taught teams to distrust recommendations: a JVM that was sized by
its average memory is killed the next day.

## Decision

### Shape
1. **Waste and right-sizing are rules, not a model.** Like Cluster Doctor's detectors they are pure
   functions over what was read (`products/cost/waste.py`, `products/cost/rightsize.py`). They work
   with no AI model configured. Nothing here changes a cluster: applying a recommendation is a
   separate decision (ADR 0063).
2. **Every finding carries its evidence**: the numbers that were seen, in sentences, how long they
   were measured, what to do, and a complete command where one command does it. Confidence is a
   word, never a score. **A command that stops or deletes something is never the first thing
   offered.** The first is a read-only one that shows whether the finding is right (`kubectl
   describe ...`); the other is marked, and the page shows it second, behind a click.
3. **One finding per thing.** A workload that is idle is not also over-requested. A namespace where
   every workload is idle is one finding, not one per workload. So the findings add up to the
   headline without counting money twice.

### Right-sizing
4. **Measured per container of a workload**, from the busiest pod in each hour (ADR 0060's own
   history, up to 14 days). With no history yet, a recommendation is still made from the one
   measurement metrics-server has now, marked "a first look" with low confidence.
5. **CPU request = the 95th percentile of the hourly peaks.** CPU is compressible: a short burst
   above the request is slowed, not killed.
6. **Memory request = the highest use ever seen, plus 15%.** Never below it. Memory is not
   compressible, and the price of being wrong is a killed container.
7. **Raising wins over lowering.** A container that was killed for running out of memory in the
   last 14 days (seen on the pod, or remembered by Watch) gets its limit plus 25%, whatever the
   measurements say. A container whose CPU sits at 95% of its limit gets more CPU.
8. **A small change is no recommendation**: under 20% of the request, or under 50m of CPU and 64 Mi
   of memory. Nobody should restart pods for ten millicores.
9. **A limit moves only when it must**: when the new request would be above it, or after an
   out-of-memory kill. KubeiQ does not invent limits.
10. **Confidence follows the history**: most of a week measured is high, a day or more is medium,
    less is low.
11. **Risk notes are part of the recommendation.** A JVM or Python process (recognised from the
    image and command) sizes its heap from the limit when it starts, so lower memory needs a
    restart and a check of the heap flags. An autoscaler that scales on the same resource will
    react to the change. A container without requests is told what that costs it.
12. **Values are rounded up to what a person would type**: 5m steps under 100m, 10m under a core,
    16 Mi steps under a GiB, 64 Mi above.

### Waste
13. **The detectors**: idle workloads (under 5m of CPU a pod, now and at every hourly peak
    measured), abandoned namespaces, requests at least twice the recommendation, workloads whose
    pods never became ready for a day, nodes that hold only DaemonSet pods, volumes no claim
    holds, bound claims no pod mounts, load balancers with no ready endpoint, and workloads at
    zero replicas for at least a week (no cost, listed for tidiness).
14. **Cautious by default.** System namespaces are left out, and so are KubeiQ, its agent and its
    node checks, in their namespaces and by their labels anywhere. Anything younger than a day is
    left alone. Nothing is called idle from one measurement: every container needs a history
    that agrees. A check that needs something KubeiQ may not read (endpoints) reports nothing
    instead of guessing.
    **A finding never advises deleting what something still needs.**
    - A claim is in use when a pod mounts it, *or* when any Deployment, StatefulSet, DaemonSet,
      ReplicaSet or Job template names it, a StatefulSet made it from its claim templates, or a
      CronJob's job template names it, whether or not that workload runs a pod right now. Such
      a claim is listed with low confidence, names its owner, says to decide about the owner
      first, and has no delete command.
    - A load balancer whose selector matches a workload at zero is the same: named, no delete
      command.
    - **A delete command needs a complete picture.** There is none when any kind that makes
      pods (Deployments, StatefulSets, DaemonSets, ReplicaSets, Jobs, CronJobs) could not be
      read, when the claim or the Service is itself owned by another object (an operator's
      database, hibernated or not; a gateway), or when a load balancer's selector picks any
      pod at all, ready or not. The finding stays, with low confidence, and says which.
    - What a workload asleep on a schedule needs when it wakes is not a finding at all, and
      neither is anything at rest in a namespace that has a sleep schedule (ADR 0065).
    - A workload at zero that a HorizontalPodAutoscaler targets is held there by an autoscaler
      (KEDA makes such an autoscaler for every ScaledObject, also at zero): not a finding.
    - **KubeiQ does not claim an age it cannot know.** The cluster does not record when a
      workload went to zero or when a claim was last mounted. A workload at zero is dated from
      KubeiQ's own measurements, "at least" since it last measured a pod of it, or since it
      started measuring the cluster and never saw one, and is not listed before that is a week.
      It has no delete command. A claim says that KubeiQ does not know when it was last mounted.
    - Confidence follows: an unmounted claim, a load balancer in front of a workload at zero and
      a workload at zero are low; a Released volume, which still holds its claim's data, is
      medium.
15. **KubeiQ says what it cannot see.** Idle is judged by CPU. Network traffic and disk activity
    are not measured, and each idle finding says so.
16. **Savings are capacity, and the page says so.** Lower requests free room on nodes. The bill
    falls when nodes are removed, by an autoscaler or by hand. The headline is "could be saved",
    priced exactly like the rest of Cluster Cost (ADR 0060).

## Consequences
- The first visit already shows a savings number with its evidence, with nothing installed.
- The numbers are conservative. A team with a week of history gets more and surer findings than on
  day one, and the page tells them so.
- Percentiles come from hourly peaks, not raw samples. That is coarser than Prometheus. When the
  Prometheus provider exists it slots in front of the recorded history (the `UsageHistory`
  interface) and the rules do not change.
- Runtime detection is a word list over image and command. It misses custom base images; the cost
  of a miss is a missing note, not a wrong number.
