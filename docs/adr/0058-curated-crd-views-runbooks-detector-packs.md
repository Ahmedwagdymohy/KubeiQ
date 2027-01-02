# 0058 — Views for popular add-ons, the team's runbooks, and detector packs without code

- **Status:** Accepted
- **Date:** 2026-12-31

## Context
Three gaps, all about knowledge KubeiQ did not have.

Cluster Manager lists every custom resource, but as the columns the API server prints and a YAML
tab. For the add-ons most clusters run (cert-manager, KEDA, Karpenter, Gateway API, Argo Rollouts)
that hides the one thing people come for: is it working, and if not, why.

A team knows things about its own services that no rule or model knows: who to tell, which dashboard
to open, when to roll back and when not to. Those steps live in a wiki that nobody opens at 3 a.m.

And every rule of Cluster Doctor is Python inside KubeiQ. A team, or the community, cannot add "this
log line means that" without a release. "Detector pack" was only the name of two batches of built-in
rules (`tests/test_detectors_pack2.py`): there was no format to load.

## Decision

### Curated views
1. **One registry, one reading per kind.** `products/manager/curated.py` has `VIEWS`: one entry per
   kind with the columns of its list and one function that reads an object into a status, a
   sentence, facts, conditions in plain words and links to related objects. The list and the
   overview tab are both built from that one reading, so they cannot disagree. Adding a kind is one
   function and one line; there is no plugin interface.
2. **Kinds:** cert-manager Certificates, Issuers and ClusterIssuers; KEDA ScaledObjects; Karpenter
   NodePools and NodeClaims; Gateway API Gateways and HTTPRoutes; Argo Rollouts. Argo CD Applications
   and Flux objects are a separate piece of work and are not in this registry.
3. **Shown only where they exist.** The kinds sit in the categories they belong to (certificates and
   routes under Network, ScaledObjects under Config, node pools under Cluster, Rollouts under
   Workloads). A category lists a kind only when the cluster serves it, as before.
4. **The server reads, the page shows.** The readings are made in the backend and sent as data
   (`Curated` on the object, the view's columns on the list). The page has one generic component for
   all of them. Words the cluster wrote (condition messages) are shown as text, cut to 400
   characters, never as markup.
5. **A status that means something.** Each view decides the status from what matters for that kind:
   a certificate that the controller calls Ready but that has expired is "Expired"; one with under
   14 days left is "Expires soon"; a route whose backend is missing is "Backend not found". An
   object nobody has reported on yet is a warning, not a failure.
6. **No new access beyond reading.** The read-only role gains `get, list, watch` on cert-manager
   issuers, KEDA scaledobjects, Karpenter nodepools and nodeclaims and Argo rollouts. Clusters
   connected before this need the role applied again to see those kinds; until then the list says
   it may not read them. KEDA's replica counts come from the autoscaler it creates, which the role
   could already read. A Secret a certificate points to is a link, never read.
7. **An object of an unexpected shape never breaks a list.** A reading that fails leaves the row
   with its name and the object with its YAML.

### Runbooks
8. **A runbook is Markdown tied to a kind of problem or to an alert label.** The kind of problem is
   the name the rules give ("CrashLoopBackOff", or the `type` of a detector pack rule), compared
   without regard to letter case. An alert label is `name=value` of an alert that started the
   investigation (Alert Intake, ADR 0025). Table `runbooks` with `org_id`; at most 200, each at most
   20,000 characters.
9. **Admins write, everyone signed in reads.** Runbooks name no cluster and no namespace, so they
   are for the whole team; the form says not to put secrets in them. Adding, editing and removing
   are in the activity log.
10. **Found when the report is read**, not stored with it: a runbook written today shows on
    yesterday's report, and a removed one is gone everywhere. At most three beside one diagnosis.
    It works with no AI model.
11. **Guidance for the agent, never authority.** When a model investigates an incident, at most two
    fitting runbooks go into the prompt as `team_runbooks`, redacted and cut to 4,000 characters
    each, and every prompt is redacted again where it leaves (`agent/llm.py`). The system prompt
    says what they are: a guide to what to check, to be named when used, not evidence, and no new
    abilities. That last part does not rest on the prompt: the agent only has read-only tools, so
    nothing a runbook says can be carried out.
12. **Rendered as elements.** The page builds headings, lists, code and links itself
    (`runbook-text.tsx` over the same renderer as model answers). No HTML from the text is ever
    used, and a link goes only to an http(s) address or a page of the app.
13. **Not on public links.** A shared report (ADR 0020) does not carry the team's runbooks.

### Detector packs
14. **A pack is a YAML file of rules with nothing to run.** A rule has an id, the kind of problem it
    names, a severity, a certainty, conditions, and fixed text for the cause and the fix. There is
    no code, no expression language, no template and no regular expression: a condition is an exact
    value or a plain piece of text to find. Unknown fields are refused.
15. **Conditions come from a closed list** about one container of one unhealthy pod:
    `container_reason`, `exit_code`, `log_contains`, `event_reason`, `event_contains`, narrowed by
    `image_contains` and `pod_labels`. All given conditions must hold; several values of one
    condition are alternatives. A rule needs at least one of the first five.
16. **Read once at start from an admin's folder** (`KUBEIQ_DETECTOR_PACKS_DIR`). At most 50 files of
    256 KiB, 100 rules each. A pack with a mistake is left out as a whole and the mistake is logged
    with file and field; KubeiQ still starts. YAML is parsed with the safe loader.
17. **Pack findings join the built-in ones** and go through the same correlation: a sure pack rule
    can be the root cause, with the built-in findings beside it. Findings are named
    `pack:<pack>/<rule>`.
18. **Team Memory is not disturbed.** With no packs nothing changes. With a pack, an incident whose
    root becomes a pack rule is a different diagnosis and gets its own signature; the signatures of
    all other incidents stay as they were (`tests/test_memory_signature.py` is unchanged).

## Consequences
- Five add-ons read like built-in kinds. Every other custom resource stays as it was.
- The views know the field names of today's versions (cert-manager v1, KEDA v1alpha1, Karpenter v1,
  Gateway API v1, Rollouts v1alpha1). A field that moves shows as an empty cell, not an error.
- Not built: views for more kinds (ScaledJobs, GRPCRoutes, CertificateRequests), a list of the
  routes attached to a gateway, runbooks per cluster or per project, runbooks in the follow-up chat,
  an editor for packs in the app, packs that look at anything but pods (nodes, Services, Jobs),
  reloading packs without a restart, and a signature on a pack file.
- Tried on a kind cluster with the real cert-manager and Gateway API definitions and objects whose
  status was set by hand; no controller ran there. KEDA, Karpenter and Argo Rollouts were only
  tried in tests with objects shaped like the real ones.

## Amended 2026-12-31
After a security review, two limits on what a detector pack can say (decision 17):

- **A pack never speaks for a problem KubeiQ found itself.** A pack rule whose `type` equals the
  type of a built-in finding on the same workload is ranked behind every other finding there, so
  it cannot become the root cause, change the title, or replace KubeiQ's fix commands. It is not
  counted as another occurrence of the built-in finding either. It stays listed as related. A rule
  with a type of its own can still be the root cause, as before.
- **A pack's `fix` is words, with their origin.** It is shown as `From the detector pack <name>:`
  and the text, with backticks turned into quotes so no part of it is set as code. It has no
  commands, so nothing of it gets a copy button; those are only on commands KubeiQ built.

## Amended 2026-12-31 (third review round)
- **A pack never takes the root cause from a built-in finding** (replaces "a rule with a type
  of its own can still be the root cause"). `detectors/correlate.py` ranks every pack finding
  behind every built-in finding of the same workload, whatever its type, severity or
  certainty. A pack finding is the root only where the built-in rules found nothing. The cost:
  a team's sure rule no longer replaces a vague built-in cause; it shows as related, and the
  model sees it there.
- **Pack text holds nothing invisible.** Every text of a pack (conditions, summary, cause, fix,
  description, version) loses its control characters and the characters that reorder or hide
  text when the pack is read; a line break or tab becomes a space (`packs._plain`). Text that
  is empty afterwards is refused like any empty text.
