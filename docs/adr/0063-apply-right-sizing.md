# 0063 — Applying right-sizing: a reviewed change, watched, taken back when it goes wrong

- **Status:** Accepted
- **Date:** 2026-12-31
- **Extends:** ADR 0009 (cluster changes), ADR 0023 (Apply Fix), ADR 0062 (right-sizing)

## Context
A recommendation nobody applies saves nothing. The tools that apply them do it with an agent that
has write access all the time and decides by itself, and teams turn that off after the first
outage. KubeiQ already has one gate for changes (ADR 0009) and a review-then-apply flow that the
API server checks with a dry run (ADR 0023). Right-sizing should be one more change through that
gate, not a second way to write to a cluster.

## Decision
1. **A person applies, one workload at a time.** There is no "apply all" and nothing is applied on
   a schedule. Unattended changes are a later decision with its own ADR.
2. **The same gate as every change** (`auth/changes.allow_change`): the admin switch is on, the
   person has the `fix` permission in that namespace, a production cluster's name is typed, and
   every attempt, allowed or refused, is in the activity log (`cost.rightsize`,
   `cost.rightsize.revert`).
3. **The browser names a workload and nothing else.** The server works the recommendation out
   again, checks that the live object still holds what the recommendation saw, plans the edits and
   has the API server try them (server-side dry run). The review shows the fields, the YAML diff of
   what would be stored, who else manages the object (Argo CD, Flux, Helm), the risk notes of ADR
   0062 and, with Cluster Manager on, what depends on the workload (Blast Radius).
4. **Apply sends exactly what was reviewed**, bound to the object's uid and version. A workload
   that changed in between is refused by the API server, never overwritten. A review lasts ten
   minutes, belongs to who asked for it and is used once. **The change is written down before it
   is sent**: it is "applying" in the ledger and in the activity log first. An answer that never
   comes (a timeout, a 5xx) leaves it there, and the watch settles it from the workload itself:
   applied if the values are in place, dropped if they are not after two minutes.
   KubeiQ does not apply a recommendation that rests on less than 24 measured hours, does not
   apply to a paused Deployment or an `OnDelete` StatefulSet or DaemonSet (the new values would
   reach no pod), and never resizes itself or its agent. A container that is in the pods and not
   in the template (a sidecar a webhook adds) is left out of the change.
5. **The change is made on the workload's template.** Its pods are replaced under the workload's
   own rollout rules and disruption budgets. This is what lasts: new pods, scale-ups and restarts
   all get the new values.
6. **No in-place pod resize yet.** Kubernetes can resize a running pod without a restart (the
   `resize` subresource, stable in 1.35), but a pod resized in place while its template is
   unchanged falls back to the old values on the next restart, and changing the template restarts
   it anyway. Used on its own it would make the ledger lie. It fits as a "try it without a
   restart first" step before the lasting change, and is left for that.
7. **KubeiQ watches after the change** (30 minutes to 24 hours, one hour by default) and **puts the
   old values back by itself** when a pod of the change's own rollout:
   - was killed for running out of memory, if the change lowered a memory value, or
   - keeps restarting (3 restarts, or CrashLoopBackOff), if the change lowered a value, or
   - cannot be scheduled for 5 minutes, if the change raised a request.
   Only what the change could have caused counts: a change that gave a container more memory is
   not taken back because the container still runs out. The last two count only if every pod was
   ready before the change. **Whose pods:** the pods owned by the workload's present revision
   (the Deployment's current ReplicaSet, the StatefulSet's update revision), never pods that
   only carry the same labels, and a selector without `matchLabels` is no obstacle. **Whose
   clock:** a pod is "after the change" by the time the API server stored the change, not by
   KubeiQ's clock. **Whose rollout:** if the pod template changed again during the watch (CI
   shipped an image), the pods are no longer the ones this change made; the watch ends, the
   values stay, and the ledger says why.
8. **KubeiQ only takes back what is still its own.** If the fields no longer hold the values it
   wrote (GitOps reverted them, a person edited them), it stops watching and says so. It never
   fights another writer.
9. **A person can take a change back** while it is in effect, through the same gate.
10. **The savings ledger is the list of these changes**: who, when, what, how it ended, the
    estimated saving a month at the prices of that day (of the containers the change wrote,
    not of a sidecar it left out), and what it has saved. **It under-claims.**
    KubeiQ looks at every change in effect once an hour, long after the watch, and counts an hour
    only when the values were still in place and the workload ran with them: nothing while it is
    at zero (asleep on a schedule, which counts that time itself), paused, or half rolled out
    beyond the half; nothing for time KubeiQ did not look (at most two hours per look); nothing
    once the values are gone (GitOps put the old ones back), which ends the entry as "changed".
    Totals add up entries in the price sheet's present currency only; others are listed, never
    converted and never added.
11. **With cluster changes off, KubeiQ writes nothing**, a revert included. So the switch does
    not go off over KubeiQ's head: turning it off (and removing a cluster) first shows what
    KubeiQ holds and settles it as part of the same confirmed action. Each watched change gets
    one last look, which takes back what got worse; then its watch ends, and the ledger says
    who ended it. If a cluster cannot be reached, the switch stays on and the answer names what
    is still watched and the `kubectl set resources` command that puts the old values back;
    an admin may go on anyway, and those commands go to the activity log. A regression seen
    after that is not taken back: the change is marked as needing a person, and a notification
    says so with the same command.
12. **Every move is on record and the important ones are told.** Applying, landing, kept,
    changed, gone, dropped, a revert that has to wait for a rollout: each is in the activity log.
    A revert goes to the notification channels when the rule `cost.revert` is turned on. A
    revert that failed or was not allowed needs a person, so its rule (`cost.stuck`) is **on
    by default**.
13. **Nothing is turned off or deleted over something held.** After the release KubeiQ asks
    once more what it holds, as the database has it at that moment, and refuses (409) if there
    is anything, whoever acted in between. A cluster removed anyway leaves, for each watched
    change, the command that puts the old values back in the activity log and the server log
    before the record is deleted.

## Consequences
- The watch is a background loop in the API process (every minute). **Several API replicas are
  safe**: a lease in the database (`cost_leases`, one row a name, taken with a single UPDATE that
  works on SQLite and Postgres) lets one replica run the loop and another take over when it
  stops, and a second lease per change keeps the loop, an undo and an apply from acting on the
  same change at once. An earlier version of this record said the object's version alone made
  that safe; it did not protect KubeiQ's own row, where a late "changed" could overwrite
  "reverted".
- A regression after the watch window is not reverted. Watch (the rules) still reports it, and
  right-sizing will recommend more memory after an out-of-memory kill (ADR 0062).
- GitOps-managed workloads are changed in the cluster only. The review warns, and the lasting fix
  is in Git. Opening a pull request is the planned next step.
- Savings are capacity until nodes are removed (ADR 0062). The ledger says "estimate".
