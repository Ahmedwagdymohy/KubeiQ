# Install on Kubernetes with Helm

Runs KubeiQ inside a cluster instead of on a machine with Docker. It is the same platform with every
product. The cluster it runs in is connected from the start, read-only, and you can connect others
as usual.

## Requirements

- Kubernetes 1.29 or newer, and Helm 3.8 or newer
- A StorageClass for one 10 GiB volume. The cluster's default class is used unless you name one
- The right to create ClusterRoles, for the read-only access to the cluster

## Install

```bash
helm install kubeiq oci://ghcr.io/ahmedwagdymohy/charts/kubeiq \
  --namespace kubeiq-system --create-namespace
kubectl -n kubeiq-system rollout status statefulset/kubeiq
```

Add `--version <version>` to pin a release. From a clone of the repository, use `./deploy/helm/kubeiq`
instead of the `oci://` address.

Everything runs in one pod, `kubeiq-0`: the app, the API, the proxy in front of them and Postgres. It
meets the "restricted" Pod Security Standard.

## First Sign-In

1. Open KubeiQ. Without an ingress, forward a port and go to `http://localhost:3000`:

   ```bash
   kubectl -n kubeiq-system port-forward service/kubeiq 3000:80
   ```

2. Read the master key and sign in with the user name `admin`:

   ```bash
   kubectl -n kubeiq-system exec kubeiq-0 -c backend -- cat /data/.kubeiq-master-key
   ```

3. Create a project. The cluster KubeiQ runs in is listed as `in-cluster`: tick it. Rename it under
   **Settings › Clusters**, or set `cluster.name` before you install.
4. Open **Cluster Doctor**, pick the cluster and a namespace, and run an investigation.

To connect more clusters, see [Connect Clusters](connect-clusters.md). KubeiQ must have an address the
machine running the connect command can reach.

## Open It to Your Team

Put your settings in a file and pass it with `-f kubeiq.yaml` on every install and upgrade.

### With an Ingress

```yaml
ingress:
  enabled: true
  className: nginx
  host: kubeiq.example.com
  tlsSecret: kubeiq-tls
  annotations:
    cert-manager.io/cluster-issuer: letsencrypt   # if cert-manager makes the certificate
    nginx.ingress.kubernetes.io/proxy-read-timeout: "3600"
```

The long read timeout keeps an idle terminal open. Live progress works without it: KubeiQ sends
something every 15 seconds and tells the proxy not to buffer. Other controllers have a setting of the
same kind.

### With a Gateway

```yaml
httpRoute:
  enabled: true
  host: kubeiq.example.com
  parentRefs:
    - name: public
      namespace: gateways
```

Set `httpRoute.https: false` if the Gateway serves the host over plain HTTP. If your Gateway limits how
long a request may take, raise the limit for this route.

### Behind Something Else

When a load balancer ends TLS, or you write the Ingress yourself, tell KubeiQ its address:

```yaml
url: https://kubeiq.example.com
```

The address is used for links in alerts and for [Sign In with Google](google-sign-in.md). It also makes
KubeiQ believe the `X-Forwarded-Proto` header from private addresses, which marks cookies as Secure. If
your pods have addresses outside the private ranges, such as `100.64.0.0/10`, list them in
`trustedProxies`.

## AI Model and Other Settings

Most settings are in the app, under **Settings**. To set them from outside, use `env` for plain values
and an existing Secret for keys. The names are those in
[`backend/.env.example`](../../backend/.env.example):

```bash
kubectl -n kubeiq-system create secret generic kubeiq-settings --from-literal=KUBEIQ_LLM_API_KEY=<key>
```

```yaml
env:
  KUBEIQ_LLM_MODEL: openai/gpt-4.1
envFromSecret: kubeiq-settings
```

## Your Own Postgres

```bash
kubectl -n kubeiq-system create secret generic kubeiq-database \
  --from-literal=KUBEIQ_DATABASE_URL='postgresql+asyncpg://<user>:<password>@<host>:5432/<database>'
```

```yaml
database:
  existingSecret: kubeiq-database
```

Characters such as `@` and `/` in the password must be percent-encoded. Setting this on an existing
install starts with an empty database there: back up first and restore into it, as below.

## What KubeiQ May Do in Its Own Cluster

Its service account has the [read-only role](../../deploy/rbac/kubeiq-readonly.yaml), without Secrets. Only
the API container holds its token.

[Cluster changes](cluster-changes.md) need two switches: `cluster.changes: true` in the values, which adds
the [changes role](../../deploy/rbac/kubeiq-changes.yaml), and **Cluster Changes** in Settings.

With changes on, the role is cluster-wide: it can create pods and open a terminal in any namespace. Two
things follow.

- **KubeiQ's own namespace cannot be changed from KubeiQ**, by anyone. Its pod holds the master key and the
  key that decrypts saved credentials, so KubeiQ refuses changes, terminals and file browsing there, and
  records the attempt. Manage that namespace with kubectl. This also holds when the same cluster is
  connected a second time, with a kubeconfig or the Agent.
- **An editor acts with KubeiQ's rights, not their own.** A pod they create can run under any service
  account of that namespace. Do not give editors `kube-system` or other namespaces with powerful service
  accounts, and remember that a project covering the whole cluster includes them.
- **An editor on this cluster is as trusted as an admin of its nodes**, unless every namespace they can
  edit enforces the `baseline` Pod Security level:

  ```bash
  kubectl label namespace shop pod-security.kubernetes.io/enforce=baseline
  ```

  A pod that reaches a node can read every Secret on it, KubeiQ's keys included. KubeiQ refuses YAML
  that asks for that on the cluster it runs in: `hostPath` and other volumes that are not the
  namespace's own, `hostPID`, `hostIPC`, `hostNetwork`, `privileged`, added capabilities, a node name,
  host ports, unconfined profiles. This covers what is applied through KubeiQ. It does not cover a pod a
  controller makes for the editor (a custom resource of an operator, for one), and only Pod Security
  stops that. To let KubeiQ apply such YAML on this cluster, set `KUBEIQ_ALLOW_HOST_PODS_ON_HOME_CLUSTER:
  "true"` under `env`. Other clusters are not affected by the rule.
- **Draining the node KubeiQ runs on moves KubeiQ too.** KubeiQ is stopped with the node's other pods and
  starts again on another node; the drain goes on in the cluster, but its result is not shown.

In production, keep the two keys in a Secret of your own (`keys.encryption.existingSecret`,
`keys.master.existingSecret`): it is backed up with your other Secrets and is not lost with the volume.

`cluster.enabled: false` gives KubeiQ no access to the cluster it runs in.

`networkPolicy.enabled: true` closes every port but the web port, and `networkPolicy.from` limits who
may use that one. It needs a network plugin that enforces NetworkPolicies.

## Back Up

The volume `data-kubeiq-0` holds the database and both keys. Copy the database and the keys:

```bash
kubectl -n kubeiq-system exec kubeiq-0 -c postgres -- \
  pg_dump -U kubeiq --clean --if-exists kubeiq | gzip > kubeiq-$(date +%F).sql.gz
kubectl -n kubeiq-system exec kubeiq-0 -c backend -- cat /data/.kubeiq-secret.key > kubeiq-secret.key
kubectl -n kubeiq-system exec kubeiq-0 -c backend -- cat /data/.kubeiq-master-key > kubeiq-master.key
```

Store the key files like passwords. The first one decrypts every saved AI key, kubeconfig and token in the
database; without it they have to be entered again. If your keys come from a Secret, back up that
Secret instead.

### Restore

Into a new cluster or namespace, with the same version of the chart:

```bash
kubectl create namespace kubeiq-system
kubectl -n kubeiq-system create secret generic kubeiq-keys \
  --from-literal=KUBEIQ_SECRET_KEY="fernet:$(cat kubeiq-secret.key)" \
  --from-literal=KUBEIQ_MASTER_KEY="$(cat kubeiq-master.key)"
helm install kubeiq oci://ghcr.io/ahmedwagdymohy/charts/kubeiq --namespace kubeiq-system \
  --set keys.encryption.existingSecret=kubeiq-keys --set keys.master.existingSecret=kubeiq-keys --wait
gunzip -c kubeiq-<date>.sql.gz |
  kubectl -n kubeiq-system exec -i kubeiq-0 -c postgres -- psql -U kubeiq kubeiq
kubectl -n kubeiq-system rollout restart statefulset/kubeiq
```

`fernet:` says that this is a generated key and not a passphrase. Do not leave it out. Keep the two `keys`
settings in your values file: later upgrades need them too.

## Upgrade

1. Take a backup.
2. Upgrade with the same values file you installed with:

   ```bash
   helm upgrade kubeiq oci://ghcr.io/ahmedwagdymohy/charts/kubeiq -n kubeiq-system -f kubeiq.yaml
   ```

3. KubeiQ is away for a few seconds while its pod is replaced. Database migrations run before it is
   ready again. Keys, data and sign-ins stay.

If the new pod does not become ready, `helm rollback kubeiq -n kubeiq-system` brings the old one back. A
release that changed the database may need the backup as well.

Argo CD and Flux work like any other install: the chart holds no secrets and renders the same objects
every time.

## Uninstall

```bash
helm uninstall kubeiq -n kubeiq-system
```

This removes KubeiQ and its access to the cluster. **The volume stays**, with the database and the keys:
install again under the same name and namespace and KubeiQ is back as it was. Secrets you created stay
too. To remove the data for good, which cannot be undone:

```bash
kubectl -n kubeiq-system delete pvc data-kubeiq-0
```

## What Can Go Wrong

| What you see | Cause and fix |
|--------------|---------------|
| The pod stays `Pending` | No StorageClass, or no room on a node. `kubectl -n kubeiq-system describe pod kubeiq-0` says which. Set `persistence.storageClass` |
| `CreateContainerConfigError` | A Secret named in the values does not exist, or lacks the key |
| `updates to statefulset spec ... are forbidden` | The volume's size or class changed. Both are fixed after the first install. Put the old values back, and enlarge the claim itself if its class allows that |
| `persistence.enabled=false needs ...` | Without a volume KubeiQ would lose its keys with every restart. Bring your own database and keys, or keep the volume |
| Signing in over HTTPS works, but the connect command shows `http://` | KubeiQ does not trust your proxy's headers. Set `url`, and `trustedProxies` if its address is not a private one |
| The terminal closes after a minute | Raise the read timeout of the ingress or Gateway |

Logs: `kubectl -n kubeiq-system logs kubeiq-0 -c backend`. The other containers are `frontend`, `proxy` and
`postgres`.
