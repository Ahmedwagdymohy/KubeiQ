# 0028 — Helm chart: one pod, keys made by the app, its own cluster read-only

- **Status:** Accepted
- **Date:** 2026-12-25
- **Extends:** ADR 0006 (one install), 0010 (one origin, published images), 0011 (connecting clusters)

## Context
Docker Compose was the only way to run KubeiQ. Teams that keep everything in a cluster need the same
platform there: installed with one command, by a chart that also works in Argo CD and Flux and in
namespaces with strict Pod Security.

Three things make that different from Compose. There is no installer to generate secrets. A chart is
rendered again and again, by people and by controllers. And the cluster to look at is the one KubeiQ
runs in.

## Decision

### One pod
1. **One StatefulSet with one pod**: proxy, app, API and, by default, Postgres. The proxy serves the
   Caddyfile of Compose (`deploy/Caddyfile`), so both installs have the same routes and headers. One
   Service, one volume, nothing else to operate.
2. **Exactly one replica, and no value to change it.** More would be wrong today:
   - Watch, the alert engine, the usage sampler and alert intake are loops inside the API process. Two
     processes scan twice and send every alert twice.
   - Investigation progress goes through an in-process broker, so a browser connected to the other
     replica sees nothing. At startup a process marks running investigations as interrupted,
     including those of its neighbour.
   - Clusters and the license are held in memory and refreshed by the process that saved them. Sign-in
     throttling and alert intake limits count per process.
3. **A StatefulSet and not a Deployment**, even one with the `Recreate` strategy: only a StatefulSet
   promises that the old pod is gone before a new one starts, also when a node is lost. The cost is
   about ten seconds of downtime per upgrade. `podManagementPolicy: Parallel` lets a rollback replace a
   pod that never became ready.
4. **Postgres is a native sidecar** (Kubernetes 1.29+), up before the API and down after it. It listens
   on a Unix socket in a folder only the API container shares, and on no port. So there is no database
   password to generate, store, rotate or leak. Any other Postgres works through an existing Secret.

### Keys that a re-render cannot replace
5. **The app makes the encryption key and the master key itself**, on its volume, at the first start, in
   files that are created once and never overwritten. This is what it already did outside the
   installer. The chart holds no secret and generates nothing, so rendering it twice gives the same
   objects (a test checks this).
   Rejected:
   - **`randAlphaNum` with `lookup`.** `lookup` returns nothing in `helm template`, Argo CD and a dry run,
     so each render makes a new key, and the next sync replaces the one that decrypts everything.
   - **`randAlphaNum` with `resource-policy: keep` or a pre-install hook.** The key still changes in GitOps
     tools, which do not run Helm's lifecycle the same way.
   - **A Job that creates a Secret.** It needs another image and the right to write Secrets, for a file
     the app can write itself.
6. **Each key, and the database URL, can come from an existing Secret** instead. The reference is
   required, so a missing Secret stops the pod instead of letting the app make another key.
   `KUBEIQ_SECRET_KEY=fernet:<contents of the key file>` uses a generated key as it is, so a key can move
   into a Secret later, or into a new install with a restored database.
7. **The volume survives the release.** Its claim comes from the StatefulSet, which Helm and GitOps tools
   do not own. Uninstalling and installing again under the same name brings everything back. Database
   and keys share the volume, so neither can be lost alone. Without a volume the chart refuses to
   install, unless the database and both keys come from outside.
8. NOTES print the command that shows the master key, never the key.

### The cluster KubeiQ runs in
9. **A new source, `in-cluster`** (`clusters/incluster.py`), next to kubeconfig, upload, GKE and token. It
   uses the pod's service account token, which Kubernetes renews, and lists one cluster,
   `in-cluster:self`, when `KUBEIQ_IN_CLUSTER_NAME` is set. The chart sets it. The name can change; the
   id, projects and history stay. Like any connected cluster it still has to be added to a project
   (ADR 0012); Welcome offers it.
10. **The roles are those of `deploy/rbac`.** The chart reads the rules out of copies of those files
    (`make sync-chart`), and a test compares the copies. `cluster.changes` binds the changes role too. It
    is off by default, and the switch in Settings still decides (ADR 0009).
11. The names of cluster-wide objects hold the namespace and the release, so they never meet those of
    `connect.sh` or of another KubeiQ. `connect.sh --remove` no longer deletes the namespace `kubeiq` when
    KubeiQ or its volume is in it.

### Secure by default
12. The pod passes the **restricted** Pod Security Standard: non-root, no privilege escalation, no
    capabilities, `RuntimeDefault` seccomp, and a read-only root file system in every container. The
    images needed no change. Caddy keeps `NET_BIND_SERVICE`, the one capability the standard allows: its
    binary carries it as a file capability and does not start without it.
13. **Only the API container gets the service account token**, and only when the cluster is enabled.
14. Forwarded headers are believed from private addresses once KubeiQ has a public address (ingress,
    HTTPRoute or `url`), and from nobody before that. They decide whether cookies are marked Secure.
    The API itself believes only the proxy in its pod.
15. An optional NetworkPolicy leaves only the web port open. Outgoing traffic is not limited: the
    clusters, model and channels KubeiQ calls are chosen in the app.

### Versions
16. The chart's version is the app's version, and images are pinned to it. Proxy and Postgres are the
    images of Compose. A test checks all of it, so a release that forgets the chart fails.

## Consequences
- An upgrade means a few seconds without KubeiQ. Running several API replicas needs a shared broker and
  leader election first; then the chart can offer it.
- Whoever may open a shell in KubeiQ's pod can read its keys. With `cluster.changes` on, that includes
  project editors whose project covers KubeiQ's namespace, so the user guide tells admins to leave
  that namespace out of projects.
- The claim's size and class are fixed after the first install, as with every StatefulSet.
- The bundled Postgres is for one KubeiQ, without replication or automatic backups. Teams that need those
  bring their own database.
- Fixed user ids mean OpenShift needs an SCC that allows them.
