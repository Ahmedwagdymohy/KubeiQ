# 0023 — Apply Fix: a reviewed, checked and reversible change from a diagnosis

- **Status:** Accepted
- **Date:** 2026-12-25
- **Extends:** ADR 0009 (opt-in cluster changes), ADR 0005 (hybrid diagnosis)

## Context
Cluster Doctor ends with a command to copy. Most of the way from there to a working workload is
mechanical: paste it, watch the rollout, scan again. Doing that inside KubeiQ is useful, and it is
also the most dangerous thing KubeiQ could do: a diagnosis is built from logs, events and labels
that anyone with a pod can write, and sometimes by a model.

## Decision

### What may be changed
1. **Typed changes, never commands.** A detector adds a `Change` (`detectors/changes.py`) to its
   finding: which field of which object, what it held (`was`) and the new value. The server never
   parses or runs the command it shows, and the browser sends an incident id, not a change.
2. **A small allowlist**, seven kinds that the rules already produce with complete values: a
   container's image tag, a missing environment variable, a probe's port, a CPU or memory request
   or limit, a Service selector value, an autoscaler's target name and an Ingress backend's Service
   name. On six kinds of object, each with a fixed API path. Everything else stays a command.
   Restart, undo of a rollout and scaling are not in it because no rule produces them as a fix;
   Cluster Manager has them.
3. **Not offered:** anything about Secrets, RBAC, quotas, webhooks or other cluster-wide objects,
   and anything that deletes, re-creates or creates an object. An environment variable whose name
   says it is a credential (`DB_PASSWORD`) is not offered either: it belongs in a Secret.
4. **Never a model's.** The change comes from the rule. When a model's commands replaced the
   rule's command in the diagnosis, no change is offered.
5. **Everything read from the cluster is validated again** when the change is planned: names and
   values against strict patterns, an image keeps its repository, and each field must still hold
   what the detector saw. Otherwise the answer is "investigate again".
6. **A value only a person knows** (a variable's value, a tag) is asked for and validated. A
   variable's value may be a credential: it is hidden while typed, stored encrypted and only as long
   as undo needs it, masked in the review, and never in the activity log, in a message or in the
   server's log. The dialog says that it will be plain text in the workload.

### Review, apply, undo
7. **Review** is a server-side dry run of the exact JSON patch, shown as a diff of the live object
   and the result, with secrets masked. What an admission webhook adds is in the diff, and a dry run
   that is refused ends there. It names Helm, Argo CD, Flux or an owning controller, because they
   will undo the change or drift from it.
8. **A review is stored on the server** with the edits (encrypted), belongs to the person who made
   it, works once and for ten minutes. Applying sends its id and, on production, the cluster's name.
9. **Bound to the object.** The patch replaces `metadata.uid` and `metadata.resourceVersion` with the
   values of the review, so the API server itself answers 409 when anything wrote the object since.
   There is no retry: the person reviews again. A state change in the database (`review` to
   `applying`) makes sure one review is applied once, whoever clicks and however many processes run.
10. **ADR 0009 applies at every step**, checked by the same function Cluster Manager uses
    (`auth/changes.py`): the switch, editors and admins, the typed production name, and a record of
    every attempt, refused and failed ones included. Review skips only the typed name, since it
    changes nothing and is followed by apply. Personal API tokens and MCP cannot use any of it: no
    route is marked `@reads`.
11. **When the cluster does not answer**, KubeiQ reads the object again and says what it finds:
    applied, unchanged, or "not known", which can be asked again. It never sends the change twice.
12. **Undo** restores the previous values for 24 hours, with the same checks. It is bound to the
    values rather than the version, which moves with every status update: if a field no longer holds
    exactly what was applied, undo refuses instead of overwriting someone's later change.

### Did it work?
13. **The same rules decide, not a model.** KubeiQ watches the rollout for up to three minutes and
    runs the detectors on the namespace. "Fixed" needs a finished rollout and rules that stay quiet
    for 15 seconds, since a container that crashes at startup looks healthy for a moment. "Still
    there" needs the problem on pods made after the change, for 45 seconds. Anything else is "not
    known yet", with the reason and Check Again.

## Consequences
- Shared code moved out of Cluster Manager into the platform: raw cluster access with path
  validation (`clusters/kube.py`) and the change gate (`auth/changes.py`).
- An object whose status changes all the time can refuse a review that took too long. Reviewing again
  is one click; loosening the check would mean applying to an object nobody looked at.
- KubeiQ's account needs `patch` on the object, which `kubeiq-changes.yaml` already grants.
- A second detector change kind needs: the type, its plan with validation, its test, and a detector
  that knows the complete value. A kind that creates or deletes objects needs a new decision.
- Undo removes a variable that was added; it does not bring back a ReplicaSet or its history.
- A check runs in the KubeiQ process. After a restart its result is "not known yet".
