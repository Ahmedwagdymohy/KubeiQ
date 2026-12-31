# 0070 — Automatic fixes from an allowlist

- **Status:** Accepted
- **Date:** 2026-12-31
- **Extends:** ADR 0009 (opt-in cluster changes), ADR 0023 (Apply Fix)
- **Decided by:** the founder, 2026-12-31 ("automatic fixes go ahead behind a new ADR")
- **Revised:** 2026-12-31, after an independent review, before any release (points 3a to 3c, 9a,
  10a, 11a and 14a, and the list of kinds went from six to five); and again after its second
  round (points 3d, 9b, 9c, 10b and 11b, and the known limits at the end)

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

   **The five kinds** (`ALLOWED` in `autofix/models.py`): probe port, memory limit, Service
   selector, autoscaler target, Ingress backend.
3a. **An image is never changed on its own.** The first version of this ADR allowed it when
   "the other pods run a tag that works". The rule that finds such a tag takes it from any
   running pod with the same repository, and pods are tied to workloads by name and labels. So
   anyone who may create a pod could have rolled a Deployment to a tag of their choice, an old
   vulnerable one included, and the check afterwards would have said "fixed". It would also
   have rolled back a rollout whose tag was not pushed yet. Which version runs is a person's
   decision. Cluster Doctor still suggests the tag, and says where it saw it. The kind can come
   back only by a new ADR, once the rule takes a tag from ready pods owned, by uid, by the
   same workload.
3b. **Of the resource changes, only a memory limit.** A container killed at its limit gets
   the limit doubled. A request set to a constant (for an autoscaler) or to half the largest
   node (for a pod that fits nowhere) is a guess with side effects, on scheduling and on how an
   autoscaler counts: those stay with a person.
3c. **A memory limit has a ceiling**: at most 4 times the limit KubeiQ first found on that
   container (kept on the first run, so ten daily doublings do not add up), and never above
   8 Gi. Both are settings an admin sees and can change. At the ceiling the run is refused.
   The smallest step a fix makes (to 256 Mi) is always within reach, so a container that
   started with 16 Mi gets that one step and no more.
3d. **A probe is moved only from a port that refuses the connection.** The ports a container
   declares are a note in its spec, not what it listens on. The rule proposes the one declared
   port when the probe asks another; that runs on its own only when the probe's present port
   answered "connection refused". A port that answers (a 404, a timeout) may be the right one:
   the fix stays with a person.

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
9a. **The pods of the finding must be the workload's, by uid.** The rules tie a pod to a
   workload by its name and labels, which is enough to explain a problem and not enough to act
   on one. Before a workload is changed, every pod the finding came from must be owned by it
   through owner references that resolve by uid on the live cluster (pod, ReplicaSet,
   Deployment; or pod, StatefulSet). One pod that is not stops the fix. The guards and the
   patch use one read of the object: if it changed in between, nothing is applied.
9b. **That check comes first, and reads by name.** It is made when Watch reports the problem,
   before a run is stored: a pod that only looks like the workload's gets no request in front
   of an editor, no message, no place in the hourly limit and does not use up the workload's
   try of the day. It is made again when the fix runs. Each pod and each ReplicaSet is read by
   its own name, never from a list of the namespace, so the size of the namespace does not
   matter. The other guards that do list (the pods behind a Service) read in pages.
9c. **An object that keeps changing is checked again, three times.** A fix is bound to the
   version of the object it was checked at, and that version moves with every status update,
   which a crash-looping workload has many of. When the object moved between the check and the
   write, KubeiQ reads it, runs every guard and reviews the fix again. After three tries the
   run ends as "will look again": nothing was changed, nobody is messaged, and it is not the
   problem's try of the day (at most three such runs a day).
10. **The same rules decide whether it worked** (ADR 0023, point 13). "Fixed" keeps the change.
    Anything else, "still there", "another problem" or "not known after three minutes", puts the
    previous values back with Apply Fix's undo. KubeiQ keeps only what it can show worked.
10a. **A run applies the change it stored, or nothing.** The exact change is kept on the run
    when it is proposed. After the fresh scan, a different change (another value, another
    container) ends the run as "gone": an approval is for what the approver saw.
10b. **A run says it is alive every 30 seconds** while it scans, applies, checks and puts back.
    Only a run silent for six minutes is taken over by another copy of KubeiQ. A run whose undo
    is refused because someone else (a person, or that other copy) is already putting the fix
    back waits for them and records how it ended; it is not "stuck" and pauses nothing.
11. **Once per problem.** The same problem on the same workload is tried once in 24 hours, whatever
    the outcome. KubeiQ never retries its own fix.
11a. **Where projects overlap, the most careful one wins.** A namespace can be in several
    projects. A fix runs there only if every one of them allows that kind; one "ask first"
    makes it ask; production needs all of them. A project that holds a whole cluster cannot
    turn fixes on in a namespace another project also holds.

### Limits and stopping
12. **Rate limits**, set by the admin: 3 automatic fixes per cluster per hour and 10 per hour in all
    by default. Past the limit KubeiQ waits; it does not queue.
13. **It stops itself.** Two fixes put back within 24 hours in one project, or one that could not be
    put back, pause automatic fixes for that project until an admin resumes them.
14. **Kill switch.** Turning the switch off stops new fixes at once and rejects the ones that wait
    for approval. A fix that was already applied is still checked and, if needed, put back: stopping
    must never leave a change nobody watches.
14a. **A paused project runs nothing**: not a new fix, not one that was on its way, not one
    that is approved afterwards. A check that itself fails ends the run as "needs a look",
    never as "applied" with nobody watching.

14b. **One hand on a workload at a time.** A workload that right-sizing changed and still watches
   (ADR 0063), and a namespace that a sleep schedule holds (ADR 0065), are left alone: nothing is
   stored, and the next scan asks again. It holds the other way too: right-sizing is refused and
   sleep waits while a fix is at work. Each side stores that it starts and only then asks about the
   other, so of two that start together at least one steps back. Two parts of KubeiQ changing one value would each take the
   other for a person, and the value from before both would be lost.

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
  checked is put back if it can be, and reported either way. A run says it is alive when it
  every 30 seconds; only a run silent for six minutes is taken over, and by one process, so a
  second copy of KubeiQ that starts meanwhile does not undo a live run.
- The hourly limits are counted and then used. One process decides one scan at a time, so they
  hold there. Two copies of KubeiQ deciding at the same instant could pass a limit by one.
- "Managed by GitOps" is read from the marks Helm, Argo CD and Flux leave. An object applied
  by a pipeline with plain `kubectl apply` is not recognised, so it can be fixed and then
  overwritten by the pipeline. The guide says so.
- The uid check can be used to stop a fix: a pod made to look like the workload's blocks it.
  That is the safe direction, and the refusal names the pod.
- Objects owned by GitOps are never patched. `autofix/delivery.py` names the call a pull request
  integration needs (`propose_change`); until one registers, the refusal tells people to change Git.
- **Known limits of the second review, not closed here:**
  - The uid check covers workloads. A Service selector, an Ingress backend and an autoscaler
    target are fixed from the object's own spec and from what it points at; nothing ties the
    finding to pods by uid there. Their guards are the ones of point 9 (it must reach no ready
    pod now, and the new target must exist).
  - The hourly limits and the one try a day are counted and then used, in one process.
  - A second copy of KubeiQ that takes a silent run over may announce the end of a run the
    first copy also ends, in the seconds between the two.
- A new kind of change is allowed here only by editing `ALLOWED` in `autofix/models.py` and this
  ADR together.
