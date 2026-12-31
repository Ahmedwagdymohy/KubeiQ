# 0050 — GitOps awareness: reading Argo CD and Flux

- **Status:** Accepted
- **Date:** 2026-12-31
- **Builds on:** ADR 0003 (cluster access), ADR 0019 (What Changed), ADR 0034 (Helm from metadata)

## Context
Most teams that run Kubernetes seriously deliver to it from Git with Argo CD or Flux. KubeiQ did not
know that. It told people to fix a workload with `kubectl`, and the tool put the mistake back at its
next sync. It showed "the image changed, with Argo CD" and could not say which commit that was.
Dashboards that show sync state exist (Lens charges for it). None joins it to a diagnosis.

## Decision

### What is read
1. **KubeiQ reads the tools' own objects from the cluster**: Argo CD `Application`s, Flux
   `Kustomization`s and `HelmRelease`s, and Flux's `GitRepository`, `OCIRepository` and
   `HelmRepository` for the address of a source. It asks nothing of Argo CD's API server or of Flux's
   controllers, runs none of their code, and embeds no MCP server of theirs (Flux's is AGPL-3.0).
2. **The read-only role gains exactly those kinds**, with `get`, `list` and `watch`. Their repository
   credentials are in Secrets, which stay unreadable. A cluster connected before this shows "cannot be
   read yet" and says to apply the role again; it never looks like "no GitOps here".
3. **Only named fields are taken.** An Application can hold Helm values and parameters, a HelmRelease
   holds values: none of that is read into an answer. A repository address loses its user name and
   password. Messages of the tools are text from the cluster: bounded, shown as text, redacted before a
   model.
4. **One vocabulary for both tools.** Sync is `synced`, `out_of_sync`, `progressing`, `failed`,
   `suspended` or `unknown`; health is `healthy`, `progressing`, `degraded`, `suspended`, `missing` or
   `unknown`. Flux has one `Ready` condition for both questions, so its reason decides which one
   failed. "Unknown" is an answer: nothing is guessed.
5. **Drift is what the tool reports.** Argo CD marks each object that differs from Git; those are
   listed. Flux corrects drift without recording it, so for Flux KubeiQ shows a revision that could not
   be applied, and nothing more. KubeiQ does not compute its own diff against the repository.

### Who manages an object
6. **The app's own list decides**: Argo CD's `status.resources`, a Kustomization's inventory, a
   HelmRelease's inventory where Flux records one, and otherwise the workloads that carry the
   release's name as labels **in the namespace the release installs to** (its `targetNamespace` or
   its own). *(Amended 2026-12-31.)*
7. **A label or annotation on the object is shown, not believed.** Anyone who may edit an object can
   write one. It counts as delivery only where the app's own list cannot say otherwise (it has none,
   or it was cut) and the object is where the app installs. Otherwise the app it names is shown only
   to people who may read that app's namespace, and nothing is done with its repository.
   *(Amended 2026-12-31. Before, a label naming any existing app made it the owner and revealed its
   repository, folder, revision and commits.)*

7a. **Only apps in a cluster's trusted GitOps namespaces are believed about what they deliver and
   from where** (added 2026-12-31). The default is `argocd` and `flux-system`; an admin changes the
   list per cluster in Settings › Git. A Flux app is trusted only when its source object is in a
   trusted namespace too. An app elsewhere is still listed and shown with its own details to people
   who may read its namespace, and to readers of a workload in the app's own namespace; it is never
   the owner used for commits, pull requests or comments (ADR 0051, decision 5). When two apps claim
   one object, the one in a trusted namespace is the owner and the answer says so.

### Which delivery a change was
8. **A change is tied to a revision by the tool's history, in time**: Argo CD's sync history (start
   and end of each sync), Flux's reconciliation history, a HelmRelease's deployments. A change that
   What Changed found (ADR 0019) and that was written during a delivery gets that revision, and the
   headline says so: "Broke 2 minutes after the image went from 1.4.2 to 1.5.0, synced by Argo CD from
   commit abc1234".
9. **Without history, only the object's latest change gets the revision the app holds now**, and it
   is worded as that ("now at"), not as a fact about the past.
10. **A change another tool made to an object that Git describes is called that**: "made outside
    Git". Replica counts are left out, because autoscalers and people change them by design.
11. **Undo commands stay, with a warning.** `kubectl rollout undo` is still the fastest way out of an
    incident, and with automatic sync it lasts only until the next one. The note says to revert the
    commit.

### Where it lives and who sees it
12. **It is platform code** (`gitops/`, `/api/v1/gitops`), like relations (ADR 0021): Cluster Manager
    lists the apps, the object panel and the Cluster Map say what delivers an object, Cluster Doctor
    puts it beside the diagnosis and gives it to the model.
13. **An app is shown to whoever may read its namespace or one it delivers to**, with only the objects
    they may read. The app object itself lives in the tool's namespace, which most members cannot
    read; what it says about their own workloads is still theirs to see. The address of the source
    repository and the revision are shown with it.
14. **The state of a cluster is read once per half minute** for everyone who asks. That no tool is
    installed is remembered for five minutes.
15. **KubeiQ does not sync, refresh or roll back an app.** It shows the tool's own command.

## Amended 2026-12-31 (security review)
- Decisions 6 and 7 changed and 7a was added, as marked above.
- Decision 3: the tools' messages are now redacted before they are shown too, not only before a
  model: a failed fetch can quote an address with a password in it.
- Decision 14: the kept state is per organisation and cluster.
- Teams that keep Argo CD Applications or Flux sources in their own namespaces see "Delivered from
  Git" as before only on workloads in that same namespace, and get commits and pull requests only
  after an admin adds the namespace to the cluster's trusted list.

## Amended 2026-12-31 (third review)
- **An app outside the trusted namespaces never wins over a cut list of a trusted one.** Argo CD
  lists only so many objects of a large app. When an app that is not believed lists an object and
  the tool's own mark on the object (decision 7) names a believed app whose list was cut and that
  installs there, the believed app is the owner, with the note that another app also claims it.
  `GET /gitops/owner` reads the object's marks in that case too. Where the marks are not read
  (commits, pull requests and rollout verdicts go by the app's own list), such an object has no
  believed owner, as before: nothing is read or written for it.
- The organisation comes from one function, `auth.deps.org_of`, in the routes of GitOps, Git and
  rollouts. It answers the one organisation of an install today.

## Consequences
- Connected clusters need the read-only role applied again to show their apps.
- Argo CD 3 no longer stores each object's health in the Application by default, so the list shows
  per-object sync and the app's health, not per-object health.
- Applications in a different cluster than their workloads (Argo CD's hub model) are read only on
  the cluster that holds the Application objects, and name objects of that cluster only when the
  destination is that same cluster. Matching a hub's Applications to other connected clusters is not
  built.
- ApplicationSets, Flux image automation, Argo Rollouts and Helm charts' values are not read.
- Tried on kind with Argo CD and Flux installed from their release manifests, with a Git server in
  the cluster. Not tried on a large installation or with Argo CD's multi-source apps.
