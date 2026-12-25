# 0034 — Helm releases from metadata, and port-forward as a command

- **Status:** Accepted
- **Date:** 2026-12-25
- **Extends:** ADR 0009 (Secrets stay unread, changes are opt-in), ADR 0011 (the read-only role)

## Context
Helm keeps every revision of a release in a Secret (`sh.helm.release.v1.<name>.v<N>`), or in a ConfigMap
with `HELM_DRIVER=configmap`. The payload holds the chart's values and the rendered manifests, Secrets
included. KubeiQ never reads Secret values, and that does not change for a convenient feature.

Helm also puts labels on that object (`owner`, `name`, `status`, `version`), and annotations on everything it
installs (`meta.helm.sh/release-name`, `meta.helm.sh/release-namespace`). Metadata-only requests return both.

People also ask to open a Service from the browser, as other dashboards do with a built-in proxy.

## Decision

### Helm releases (`products/manager/helm/`)
1. **Metadata only, with no way back.** Records and objects are listed as `PartialObjectMetadataList`, without
   the usual `application/json` alternative: an API server that cannot leave the payload out must refuse.
   What is kept from an answer is the metadata of each item, so a payload that comes anyway is dropped.
2. **A record in a ConfigMap is treated like a Secret everywhere** (`clusters.kube.hides_values`): Cluster
   Manager opens it as metadata, YAML editing refuses it, the AI's and MCP's tools do not return it, and the
   Cluster Map lists ConfigMaps as metadata.
3. **The read-only role stays without Secrets.** Kubernetes RBAC cannot allow metadata without values, so the
   right to list Secrets is the right to read them all. Where listing is refused, releases are recognised by
   the annotations on their objects. Name, namespace and chart are known; status and revisions are not, and
   the page says why and which Helm command shows them. KubeiQ does not suggest widening the role.
4. **Unknown is said, not guessed.** The chart comes from the `helm.sh/chart` label. Several charts (dependencies)
   are all named, because nothing says which one is the parent. Lists that were cut say so, and a release
   whose records were read only in part is left out instead of shown with an old revision.
5. **The last change is the newest of all times known**, not Helm's `modifiedAt` label: Helm copies that label from the
   revision before, so a failed upgrade can carry a date from weeks ago.
6. **Stuck after 10 minutes.** A `pending-*` status is normal while Helm works and permanent when it was killed.
   Helm waits 5 minutes by default; twice that is called stuck.
7. **KubeiQ does not run Helm and does not roll back.** It shows complete commands. Rolling back to the last
   revision that worked clears a stuck upgrade. A stuck first install is rolled back to itself, which repeats it
   and, unlike `helm uninstall`, deletes nothing. Tried with Helm 3.22 and 4.3.
8. **Who sees what:** a release belongs to the namespace of its records. A member sees releases of their
   namespaces only, and of a release's objects only those in their namespaces. An object there that belongs
   to a release elsewhere does not reveal that release.
9. **No detector for Cluster Doctor.** The rules never list Secrets, and with the read-only role they could not. A
   rule that stays silent on most clusters, and adds a refused request to every scan, is worse than none. The
   workloads that a failed upgrade broke are found by the existing rules.

### Port-forward (`products/manager/forward.py`)
10. **A `kubectl port-forward` command, not a proxy.** Through KubeiQ's own origin, a page of any app in the
    cluster would run with the KubeiQ session of whoever opens it: it could call the API as an admin, read every
    cluster and make changes. Whoever may deploy a pod could then become a KubeiQ admin by sending a link. A proxy
    on another origin needs its own names, certificates and sign-in, and gives KubeiQ's cluster account a right
    (`pods/portforward`) that reaches every port in the cluster. The command runs with the person's own access.
11. **From the object's real ports**, one command each, with a local port above 1023 that no other line uses.
    Where kubectl cannot do it (no selector, UDP, a headless Service with another target port, no running
    pod) the page says so instead of offering a command that fails.

## Consequences
- On clusters connected with `connect.sh`, most of what people want to know about a release needs Helm itself.
- Releases stored in SQL (`HELM_DRIVER=sql`) are known from their objects only.
- Custom resources, hooks and CRDs of a chart are not listed: hooks carry no annotations, and looking through
  every custom kind would cost a request each.
- Whoever may create objects may write these annotations, so an object can claim to belong to a release. It is
  only listed there; nothing acts on it.
