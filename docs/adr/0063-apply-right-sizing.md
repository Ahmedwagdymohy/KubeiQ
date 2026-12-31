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
   minutes, belongs to who asked for it and is used once.
5. **The change is made on the workload's template.** Its pods are replaced under the workload's
   own rollout rules and disruption budgets. This is what lasts: new pods, scale-ups and restarts
   all get the new values.
6. **No in-place pod resize yet.** Kubernetes can resize a running pod without a restart (the
   `resize` subresource, stable in 1.35), but a pod resized in place while its template is
   unchanged falls back to the old values on the next restart, and changing the template restarts
   it anyway. Used on its own it would make the ledger lie. It fits as a "try it without a
   restart first" step before the lasting change, and is left for that.
7. **KubeiQ watches after the change** (30 minutes to 24 hours, one hour by default) and **puts the
   old values back by itself** when a pod that started after the change:
   - was killed for running out of memory (always), or
   - keeps restarting (3 restarts, or CrashLoopBackOff), or cannot be scheduled for 5 minutes.
   The last two count only if every pod was ready before the change, because otherwise they say
   nothing about it; the review says so beforehand.
8. **KubeiQ only takes back what is still its own.** If the fields no longer hold the values it
   wrote (GitOps reverted them, a person edited them), it stops watching and says so. It never
   fights another writer.
9. **A person can take a change back** while it is in effect, through the same gate.
10. **The savings ledger is the list of these changes**: who, when, what, how it ended, the
    estimated saving a month at the prices of that day, and what it has saved for the time it was
    in effect. A change that was taken back counts only for that time.

## Consequences
- The watch is a background loop in the API process (every minute). With several API replicas each
  would look; the checks are idempotent and a revert is bound to the object's version, so the
  second writer is refused.
- A regression after the watch window is not reverted. Watch (the rules) still reports it, and
  right-sizing will recommend more memory after an out-of-memory kill (ADR 0062).
- GitOps-managed workloads are changed in the cluster only. The review warns, and the lasting fix
  is in Git. Opening a pull request is the planned next step.
- Savings are capacity until nodes are removed (ADR 0062). The ledger says "estimate".
