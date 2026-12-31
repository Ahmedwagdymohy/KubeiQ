# 0052 — Deployment verification

- **Status:** Accepted
- **Date:** 2026-12-31
- **Builds on:** ADR 0019 (change journal), ADR 0005 (rules first), ADR 0050 and 0051 (the commit
  and pull request behind a change)

## Context
"Did the deployment I just made break anything?" is asked after every rollout, and answered by
watching dashboards. KubeiQ already knows both halves: Watch scans every cluster with the rules,
and the change journal records each rollout. Nothing joined them into an answer.

## Decision
1. **Every rollout the journal records gets a check**: a new pod template on a Deployment,
   StatefulSet or DaemonSet. It needs no setup and no annotation. It needs Watch to be on.
2. **Rules only.** The verdict comes from the same detectors as every scan (crash loops, failed
   probes, OOM kills, image pulls, scheduling) and from the workload's own rollout status. No model
   is asked, so it costs nothing and works with no model configured.
3. **Three verdicts, and "watching" until one is reached:**

   | Verdict | When |
   |---------|------|
   | Regressed | The workload has a problem after the rollout that it did not have before, seen at least 90 seconds after it |
   | Healthy | Every pod runs the new version and no scan found a problem for 10 minutes |
   | Inconclusive | KubeiQ cannot tell, and says why: the rollout did not finish in 30 minutes, it is paused, the workload was deleted, a newer rollout replaced it, the cluster could not be read, or it was failing before the rollout and still is |

4. **What was already broken is not blamed on the rollout.** A workload with an open incident from
   before the rollout is "inconclusive" when it still fails, and "healthy" with a note when the
   rollout fixed it.
5. **A scan that could not read pods, workloads or events decides nothing.** Not knowing is never
   reported as healthy.
6. **The verdict is as fast as Watch scans.** With the default five minutes, a regression is known
   within one or two scans and "healthy" after two or three. KubeiQ adds no watcher of its own per
   rollout.
7. **The check carries what changed and where it came from**: the journal's change, and for a
   workload that Git delivers the app, the commit and its pull request.
8. **Who is told:**
   - Notification rule **A rollout made a workload worse**, on for new installs. Rule **A rollout
     finished and the workload stayed healthy**, off unless chosen. "Inconclusive" is shown and
     not sent.
   - **One comment on the pull request** the rollout came from, for any verdict, only when the
     GitOps tool's history ties the rollout to that commit and an admin allowed the Git connection
     to write (ADR 0051). The text is masked like everything that leaves KubeiQ. It is recorded in
     the activity log as `git.comment`.
9. **Shown in Cluster Manager**: a Rollouts page per cluster, regressed first, and "Last rollout" on
   a workload. People see the rollouts of namespaces they may read.
10. **Kept 30 days.** It is platform code (`rollouts/`), called by Watch after each scan, and a
    failure in it never fails a scan.

11. **A verdict is said through the outbox**, so quiet hours delay it and a slow channel does not hold
   up Watch. A rollout made by an automatic fix or by right-sizing is judged once that has ended its
   own check. The reason of a verdict can quote logs: it is shown to people who may investigate.

## Consequences
- With Watch off there are no verdicts. A rollout that happened while KubeiQ was down is picked up
  if it is less than two hours old.
- Metrics are not part of the verdict yet: a rollout that doubles latency or the error rate without
  failing a probe is "healthy". Prometheus (Phase 1) is the place to add that.
- It judges a workload, not a release across clusters or a canary. Argo Rollouts and Flagger objects
  are not read.
- Existing installs keep their saved notification rules, so the new rule is off there until chosen.
- A verdict is told at most once. If KubeiQ stops between saving a verdict and sending it, that
  alert or comment is not sent; the verdict is still shown.
- Tried with unit tests on the decision and on a kind cluster. Not tried over days on a busy
  cluster, where the number of rollouts and the 2,000-entry journal limit matter.

## Amended 2026-12-31 (review of Phase 2)
- **KubeiQ does not judge time it did not watch.** A rollout first seen more than two scan
  intervals after it happened (ten minutes by default, never more than 30) is "inconclusive" at
  once, with the reason "KubeiQ was not watching when this rolled out", and is neither sent to a
  channel nor commented on a pull request. This covers a new cluster, Watch being turned on and
  KubeiQ having been down. The second sentence of the first consequence above changes with it:
  such a rollout is still picked up for two hours, and shown, but not judged.
- **"Healthy" needs ten minutes that KubeiQ watched**, counted from when it first saw the rollout,
  not from the rollout.
- **More rollouts than one scan takes (50) wait for the next scan**, oldest first. Before, the
  oldest were never checked.
- **One process decides a check.** A verdict is written only while the check is still "watching",
  and only the process whose write succeeded sends the alert and the comment, so two replicas do
  not both tell. Each check is told on its own: one failed alert or comment does not stop the rest.
- **Where a rollout came from is looked up after the verdicts are saved**, for all rollouts of a
  scan within 20 seconds, the ones just decided first. What does not fit is tried again at the next
  scan while the check is open. A verdict told before its lookup fit names no commit and gets no
  comment.
- The rollouts list applies the caller's namespaces before its limit, and `rollouts/` takes the
  organisation as a parameter.

## Amended 2026-12-31 (third review)
- **A rollout that waited for its turn was watched.** With more than 50 new rollouts in one scan
  the rest are opened by later scans, which can be more than two scan intervals after they
  happened. A scan saw them in time, so they are opened as "watching" and judged like any other:
  a regression from the rollout's own time, "healthy" after ten minutes counted from when the
  check was opened. Only a rollout that no scan saw in time is "KubeiQ was not watching".
- Which rollouts wait is remembered in the process (at most 5,000, for two hours), not in the
  database. After a restart, or in a second KubeiQ process that scans the same cluster, a rollout
  that was left waiting and is older than two scan intervals is "KubeiQ was not watching".
- **Still told at most once.** A column that says a verdict was told would let a later scan send
  what a stopped process did not, and it would also need a claim between replicas and a way not to
  send an alert twice to the channels that already got it. That is left for when someone needs it.
- Text is cut to 8,192 characters before it is masked for a verdict's reason or a comment.
