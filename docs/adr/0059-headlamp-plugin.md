# 0059 — A Headlamp plugin that reads from KubeiQ

- **Status:** Accepted
- **Date:** 2026-12-31
- **Extends:** ADR 0018 (personal API tokens are read-only)

## Context
Headlamp is the Kubernetes project's own dashboard and is shipped inside other products. People who
work there should see KubeiQ's diagnosis where they already look at a failing workload, and reach
KubeiQ from it. Headlamp plugins are JavaScript that runs in the Headlamp page, built with Headlamp's
tooling and installed from Artifact Hub.

A plugin is a new client of KubeiQ's API that runs in a browser on another origin, inside an
application KubeiQ does not control, next to other plugins.

## Decision

### Where it lives
1. **`integrations/headlamp-plugin/`, in this repository, Apache-2.0.** It is free core. It has its
   own `package.json` and lock file and uses npm and `@kinvolk/headlamp-plugin`, as Headlamp's
   catalog expects. A folder here, not a second repository: the plugin follows KubeiQ's API, and one
   change can touch both.
2. **Nothing else depends on it.** It is not in the backend's or the app's build, not in
   `make check` and not in CI. `make check-headlamp-plugin` runs its checks and does nothing until
   `npm install` ran in the folder.
3. **Its own version**, starting at 0.1.0, and its own release tag `headlamp-plugin-X.Y.Z`. It is
   released when it changes, not with every KubeiQ release.

### What it may do
4. **Read-only, GET only.** It calls four addresses that already existed: `/auth/me` (the settings'
   test), `/clusters`, `/incidents` and `/fleet/health`. No endpoint was added for it.
5. **It talks only to KubeiQ.** No request to a cluster, no Kubernetes permission, no use of
   Headlamp's cluster proxy. What it knows about the object on screen is what Headlamp already
   loaded.
6. **A fix is text.** The command is shown with a copy button. The plugin has no way to run it, and
   will not get one: a confirmation and an audit record (ADR 0009) have no place in another
   application's page.
7. **Text from KubeiQ is rendered as text.** Root causes quote logs and events that anyone in the
   cluster can write. No HTML is set from them, and links are built only from the saved address.

### The token in the browser
8. **A personal API token (ADR 0018), kept where Headlamp keeps plugin settings:** the browser's
   local storage, in clear text, readable by other plugins. We accept this because the token only
   reads and can be revoked on its own, and we say so in the settings, the README and the user guide,
   with the advice: a viewer's token, 30 days, never an admin's.
9. **Only something shaped like a personal token is ever sent.** A value that does not start with
   `kiqpat_` makes the plugin behave as not set up. This keeps the master key, pasted by mistake,
   out of every request.
10. **The token goes to the saved address and nowhere else.** The address is reduced to scheme, host
    and port; only `http` and `https` are accepted; requests send no cookies and treat a redirect as
    an error.
11. **Headlamp's encrypted storage is not used yet.** It exists only in the desktop app and only in
    recent versions, and could not be tried here. Using it there is a later change.

### Reaching KubeiQ from another origin
12. **The admin adds Headlamp's address to `KUBEIQ_CORS_ORIGINS`.** The default does not change and
    no wildcard is offered. This is the same list that guards the MCP endpoint.
13. **The desktop app has the origin `null`.** ~~We document what adding `null` admits and leave the
    choice to the admin. We do not special-case it in KubeiQ.~~ Changed, see
    [Amended 2026-12-31](#amended-2026-12-31).
14. **No proxy through the cluster.** Reaching KubeiQ through the Kubernetes API's service proxy
    would avoid CORS, but it works only when KubeiQ runs in that cluster, and it would send the
    user's cluster credentials to KubeiQ's address.

### Which cluster is which
15. **By name first:** a Headlamp cluster is the KubeiQ cluster whose id, name or original context
    name equals it. Case is ignored only when nothing matches exactly.
16. **Never a guess.** Two candidates, or none, show nothing for that cluster and ask for a choice.
17. **A manual choice per Headlamp cluster wins**, and works without listing clusters. Headlamp in a
    cluster always needs it, because it names that cluster `main`.

### Which problem belongs to the object
18. **The plugin repeats KubeiQ's naming.** An incident is filed under a workload
    (`Deployment/shop/payment`). A pod of a ReplicaSet is its Deployment, found through the
    `pod-template-hash` label as the backend does; other pods are their controller, or themselves.
19. **Watch's incident first, then a look right now.** The open incident has the fix and the start
    time and costs one database read. Only when there is none does the plugin ask for the namespace's
    health, which reads the cluster (KubeiQ caches it for 20 seconds, the plugin for 30). That
    answer has no fix command, so the section links to Cluster Doctor for it.
20. **Workloads always get the section; other objects only with an incident.** A Pod, Deployment,
    StatefulSet, DaemonSet, Job or CronJob shows one quiet line when nothing is wrong. A Service,
    Ingress or any other namespaced object shows the section only while an incident is open for it,
    from the incident list alone, so a ConfigMap's page stays as it was and costs no look at the
    cluster. Cluster-wide objects get nothing.
21. **"Open in KubeiQ" is Cluster Doctor focused on the workload** (`/doctor?cluster&namespace&focus`).
    An incident has no page of its own to link to.

## Consequences
- Browsing workloads in Headlamp makes KubeiQ read namespaces it would otherwise read only every
  few minutes. The two caches bound it to one read per namespace in 20 seconds.
- If KubeiQ changes how it names workloads, or the shape of these four answers, the plugin must
  follow. Its tests fix the naming; nothing ties them to the backend's tests yet.
- With Watch off, the section still shows problems, without fix commands and start times.
- A plugin in the same Headlamp can read the token. Only Headlamp's encrypted storage would change
  that, and only on the desktop.
- Getting into Headlamp's default catalog view needs its maintainers to allow-list the plugin.
  Until then users see it after turning off "Only official plugins".
- The desktop app works only with `KUBEIQ_HEADLAMP_DESKTOP=true` (see the amendment below).

## Amended 2026-12-31
A security review found that `null` in `KUBEIQ_CORS_ORIGINS` did more than decision 13 said. The
list is answered with `Access-Control-Allow-Credentials`, and it is also the list the terminal and
the MCP endpoint check. So every page without an address (a local file, a sandboxed frame on any
site) became an allowed origin for all three.

- **`KUBEIQ_CORS_ORIGINS` refuses `null` and any `*`.** KubeiQ does not start with either, and
  says which entry is wrong. The terminal and the MCP endpoint refuse the origin `null` on their
  own as well.
- **The desktop app gets its own switch, `KUBEIQ_HEADLAMP_DESKTOP`, off by default.** With it on,
  KubeiQ answers the origin `null` for the four GET requests the plugin makes (`/auth/me`,
  `/clusters`, `/incidents`, `/fleet/health`), only when the request carries a personal API token
  and no cookie, with `Access-Control-Allow-Origin: null` and never
  `Access-Control-Allow-Credentials`. Other routes, other methods, the terminal and `/mcp` are not
  answered. A page gets nothing it did not already hold a token for.
- A change to what the plugin asks means a change to that list (`api/null_origin.py`).

