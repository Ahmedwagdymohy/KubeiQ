# 0074 — Policy Management reads the cluster's admission policies and drafts new ones; it applies none

- **Status:** Accepted
- **Date:** 2026-12-31
- **Builds on:** ADR 0009 (cluster changes), ADR 0016 (Cluster Security), ADR 0034 (Gatekeeper results)

## Context
Scans find what is wrong now. An admission policy stops it from coming back. Teams run Kyverno,
OPA Gatekeeper or, since Kubernetes 1.30, the built-in ValidatingAdmissionPolicy, and the
questions are the same for all three: which policies exist, do they refuse or only report, what
breaks them, and which exceptions are still open.

Two facts shape the design. Kyverno is replacing `ClusterPolicy` with CEL-based kinds
(`ValidatingPolicy` and its siblings), so anything written today in the old kind is a migration
tomorrow. And an admission policy is the one object that can stop a whole cluster from starting
pods: it is not something a tool should apply on its own.

## Decision
1. **A tab of Cluster Security, read live.** *Policies* reads Kyverno (both generations),
   Gatekeeper constraints and ValidatingAdmissionPolicy with its bindings, with the read-only
   role. No scan is needed. One list, one vocabulary: a policy *refuses*, *warns*, *reports*, or
   is *not bound* (a ValidatingAdmissionPolicy without a binding does nothing).
2. **Violations come from the engines.** Kyverno's policy reports (`wgpolicyk8s.io` and
   `openreports.io`) and Gatekeeper's audit. KubeiQ does not evaluate policies itself.
   Kubernetes' own policies report no violations through the API; the list says so.
   Results of other tools in the same reports are not counted. Messages are redacted.
3. **Exceptions must end.** KubeiQ reads when each Kyverno PolicyException ends: Kyverno's own
   `cleanup.kyverno.io/ttl` label (Kyverno deletes the object then) or the annotation
   `kubeiq.io/expires`. Exceptions that ended, end within 14 days, or never end are listed first.
   An exception KubeiQ drafts always carries the TTL label, 90 days at most, and a reason.
4. **Drafts are fixed templates, not generated text.** Eight policies as CEL, with no model
   involved: the same expression is written as a Kyverno `ValidatingPolicy` or as a Kubernetes
   `ValidatingAdmissionPolicy` with its binding. **Never a Kyverno `ClusterPolicy`.** The
   apiVersion of the Kyverno kind is the one the cluster serves.
5. **A draft starts by reporting**, leaves out system namespaces, and says both in its notes.
   Enforcing is a choice the person makes in the form.
6. **KubeiQ never applies a policy.** Not behind the cluster changes switch either: a policy
   belongs in Git, where it has an owner, a review and a history. The draft is copied, or handed
   to the connected Git repository as a pull request through `core/proposals.py`. That module is
   the seam: one call, `propose(Proposal)`, that the Git integration registers a handler for.
   Until one is registered the button is not shown and the API answers 409.
7. **User input never becomes expression text unchecked.** Registry prefixes, label names and
   pod names are matched against strict patterns before they are quoted into CEL.
8. **Access.** Reading follows the user's namespaces for violations and exceptions; policies
   are listed with the count of what the reader may see. Proposing a pull request needs edit
   access to the whole cluster and is audited.

## Revised 2026-12-31, after an independent review
- **A CEL exception always carries its namespace as a condition.** It is matched by its
  conditions, not by where it is stored. Pod names are exact, or a prefix when they end in
  `*`, compared with the pod's name and with its `generateName` (a pod of a workload has no
  name yet at admission). A name of only `*` is refused.
- **"Allowed registries" compares up to a `/`**, so `ghcr.io/acme` is not `ghcr.io/acme-evil`.
- **Debug containers are covered**: drafts match the `pods/ephemeralcontainers` subresource and
  check those containers too, except where a debug container cannot comply.
- The note of an enforcing draft says that it also refuses changes to a pod.
- **A draft looks at a new pod, or at a change to a pod's spec, and at nothing else**
  (a match condition: `request.operation != 'UPDATE' || object.spec != oldObject.spec`).
  Without it an enforcing policy also refused every update of a pod that already broke it,
  the removal of a finalizer included, which can leave such a pod unable to go away.

## Consequences
- The read-only role gains `get, list, watch` on Kyverno's kinds, policy reports and
  ValidatingAdmissionPolicy. Clusters connected before need the role applied again; the tab says so.
- Gatekeeper policies are read, not drafted: a Gatekeeper rule is Rego in a ConstraintTemplate,
  and Kubernetes' own CEL policies cover the same ground without an engine.
- Mutating, generating and image-verifying Kyverno policies are listed, not drafted.
- No violations appear for a policy until its engine has reported, which for Kyverno means the
  reports controller is on.
- **Not tried on a real cluster.** The readers are written from the engines' documented objects
  and tested against fixtures. The CEL of the drafts has not been compiled by an API server, and
  the shape of Kyverno's new PolicyException is from its documentation. Before 1.0: apply every
  draft with `--dry-run=server` on a cluster with Kyverno, and read a cluster that has reports.
