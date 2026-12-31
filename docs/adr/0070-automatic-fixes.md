# 0070 — Automatic fixes from an allowlist

- **Status:** Accepted
- **Date:** 2026-12-31
- **Extends:** ADR 0009 (opt-in cluster changes), ADR 0023 (Apply Fix)
- **Decided by:** the founder, 2026-12-31 ("automatic fixes go ahead behind a new ADR")

## Context
ADR 0009 says every change is confirmed in the UI by a person. ADR 0023 keeps that for Apply Fix: a
person reviews a dry run and clicks. Both stay true for everything a person starts.

Some fixes are found at night by Watch, are known exactly by a rule, and are the same every time: a
probe that points at a port the container does not listen on, a memory limit a container keeps
hitting, a Service whose selector has one wrong value. Waiting for a person adds hours of downtime and
no judgement. Competitors sell "self-healing" for this and none publishes how often it is wrong.

This ADR allows KubeiQ to apply such a fix without a click, and it says exactly when. It does not
change what ADR 0009 and ADR 0023 require of a change a person makes.

## Decision

### What may run on its own
1. **Only what Apply Fix can already do**, with a complete value from a rule: the typed changes of
   ADR 0023 for which nothing has to be asked. A change that needs a value from a person (a missing
   environment variable, an image tag that is only a suggestion) never runs on its own.
2. **Never a model's.** The diagnosis must come from the rules (`source == "rules"`), in the Watch
   scan that found it and again in a fresh rules-only scan made just before acting. A model is not
   called anywhere in this path, so it works the same with no AI configured.
3. **Restart, roll back and scale are not in it.** No rule produces them as a typed change today.
   Adding a kind needs the work ADR 0023 asks for, and a line in this ADR's list.

### Who turns it on
4. **Off by default, three switches deep.** Cluster changes are on (ADR 0009). An admin turns
   automatic fixes on (Settings, a second switch). An admin adds, per project, each kind of fix that
   may run there. A project with no kinds chosen gets no automatic fix. Each choice is recorded with
   who made it.
5. **Per kind: "apply" or "ask first".** With "ask first" KubeiQ prepares the fix and waits for an
   editor of that namespace to approve or reject it (in the app now, in chat later). An approval
   passes the gate of ADR 0009 as that person. A request nobody answers expires after an hour.
6. **Production is separate.** On a cluster labelled production nothing runs on its own unless the
   admin also turned on "also on production clusters" for that kind in that project. KubeiQ then
   passes the cluster's name to the gate itself: the admin's choice stands in for typing it.
7. **`KUBEIQ_AUTOFIX=false`** in the environment stops it whatever Settings say, like `KUBEIQ_WATCH`.

### How one runs
8. **It is an Apply Fix.** The engine uses `fixes/service.py` unchanged: plan on the live object,
   server-side dry run, patch bound to uid and resourceVersion, the same gate (`auth/changes.py`).
   It acts as the account `kubeiq-autofix`, whose access is one grant: editor in the one namespace
   of that fix. It cannot be signed in to and holds nothing else.
9. **The blast radius is checked first** (`autofix/blast.py`), on the live object. It refuses when
   the object is managed by Helm, Argo CD or Flux (the change belongs in Git: that is the pull
   request path), in a system namespace, a DaemonSet, paused or `OnDelete`, larger than 20 replicas,
   a `Recreate` rollout with pods that still serve, or a Service or Ingress that still reaches ready
   pods. A refusal is recorded and said; the fix stays available to a person.
10. **The same rules decide whether it worked** (ADR 0023, point 13). "Fixed" keeps the change.
    Anything else, "still there", "another problem" or "not known after three minutes", puts the
    previous values back with Apply Fix's undo. KubeiQ keeps only what it can show worked.
11. **Once per problem.** The same problem on the same workload is tried once in 24 hours, whatever
    the outcome. KubeiQ never retries its own fix.

### Limits and stopping
12. **Rate limits**, set by the admin: 3 automatic fixes per cluster per hour and 10 per hour in all
    by default. Past the limit KubeiQ waits; it does not queue.
13. **It stops itself.** Two fixes put back within 24 hours in one project, or one that could not be
    put back, pause automatic fixes for that project until an admin resumes them.
14. **Kill switch.** Turning the switch off stops new fixes at once and rejects the ones that wait
    for approval. A fix that was already applied is still checked and, if needed, put back: stopping
    must never leave a change nobody watches.

### Record
15. **Every step is in the activity log**: proposed, approved or rejected (by whom), applied,
    kept, put back, refused (why), and each change of the switches. The fix itself is recorded by
    Apply Fix as before, under `kubeiq-autofix`.
16. **Every step is announced** on the notification channels of that cluster. This message does not
    depend on the rules an admin chose for alerts: whoever turns automation on is told what it does.
17. **The evidence is kept.** The scan made before acting is stored as an investigation
    (`origin = "autofix:<run>"`), so the proof, the review and the result can be read in Cluster
    Doctor afterwards.
18. **KubeiQ counts its own results.** Settings shows how many automatic fixes were kept, put back
    and refused, so a team (and KubeiQ's own docs) can state the real revert rate.

### Approvals from elsewhere
19. `autofix/approvals.py` is the only way to decide a waiting fix: `pending(...)`, and
    `decide(run_id, approver, approve, confirm)`. The app's routes use it; a chat integration calls
    the same two functions with the KubeiQ user its chat identity maps to. It never takes a change
    from the caller, only a run id and yes or no.

## Consequences
- ADR 0009's "confirmed in the UI" now reads: confirmed by a person, or allowed beforehand by an
  admin for one kind of fix in one project, within this ADR.
- An automatic fix is undone when the rollout takes longer than three minutes, even if it would
  have worked. That is the price of never keeping an unproven change; the fix stays available to
  a person, who is not bound by the three minutes.
- The engine runs in the KubeiQ process. After a restart, a fix that was applied and not yet
  checked is put back if it can be, and reported either way.
- Objects owned by GitOps are never patched. `autofix/delivery.py` names the call a pull request
  integration needs (`propose_change`); until one registers, the refusal tells people to change Git.
- A new kind of change is allowed here only by editing `ALLOWED` in `autofix/models.py` and this
  ADR together.
