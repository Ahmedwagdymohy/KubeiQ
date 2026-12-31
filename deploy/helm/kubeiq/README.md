# KubeiQ Helm Chart

Runs [KubeiQ](https://github.com/Ahmedwagdymohy/KubeiQ) inside a Kubernetes cluster: the app, the API, a
proxy and Postgres in one pod with one volume. The cluster it runs in is connected from the start,
read-only.

```bash
helm install kubeiq oci://ghcr.io/ahmedwagdymohy/charts/kubeiq \
  --namespace kubeiq-system --create-namespace
```

Needs Kubernetes 1.29 or newer, Helm 3.8 or newer, and a default StorageClass (or
`persistence.storageClass`). From a clone, use `./deploy/helm/kubeiq` instead of the `oci://` address.

The notes after the install show how to open KubeiQ and how to read the master key. The
[user guide](https://github.com/Ahmedwagdymohy/KubeiQ/blob/main/docs/user/helm.md) covers HTTPS, backups,
upgrades and uninstalling.

## Values

Every value is explained in [values.yaml](values.yaml). The ones most installs set:

| Value | Purpose | Default |
|-------|---------|---------|
| `ingress.enabled`, `.className`, `.host`, `.tlsSecret`, `.annotations` | Open KubeiQ through an ingress | off |
| `httpRoute.enabled`, `.host`, `.parentRefs` | Open it through a Gateway API Gateway | off |
| `url` | The public address, when neither of those knows it | taken from them |
| `persistence.size`, `.storageClass` | The volume for the database, keys and scanners. Fixed after the first install | `10Gi`, the default class |
| `database.existingSecret` | Your own Postgres | a small one in the pod |
| `keys.encryption.existingSecret`, `keys.master.existingSecret` | Your own keys | made at the first start |
| `cluster.name`, `cluster.enabled` | The cluster KubeiQ runs in | `in-cluster`, on |
| `cluster.changes` | Also grant what cluster changes need | off |
| `env`, `envFromSecret` | Any setting of [backend/.env.example](https://github.com/Ahmedwagdymohy/KubeiQ/blob/main/backend/.env.example) | none |
| `networkPolicy.enabled`, `.from` | Close everything but the web port | off |

There is no replica count: KubeiQ runs as exactly one pod.
[ADR 0028](https://github.com/Ahmedwagdymohy/KubeiQ/blob/main/docs/adr/0028-helm-chart.md) says why.

## Keys

KubeiQ makes two keys at its first start and keeps them on its volume: the encryption key (saved AI
keys, kubeconfigs and tokens) and the master key (the password of `admin`). They are not part of the
release, so no upgrade, `helm template`, Argo CD or Flux can change them.

To use your own from the start, create a Secret and name it in the values:

```bash
kubectl -n kubeiq-system create secret generic kubeiq-keys \
  --from-literal=KUBEIQ_SECRET_KEY="$(openssl rand -hex 32)" \
  --from-literal=KUBEIQ_MASTER_KEY="$(openssl rand -hex 24)"
```

```yaml
keys:
  encryption: {existingSecret: kubeiq-keys}
  master: {existingSecret: kubeiq-keys}
```

To move generated keys into a Secret later, copy them. The `fernet:` in front of the encryption key
matters: without it KubeiQ takes the text as a passphrase, and what is saved can no longer be read.

```bash
key() { kubectl -n kubeiq-system exec kubeiq-0 -c backend -- cat "/data/$1"; }
kubectl -n kubeiq-system create secret generic kubeiq-keys \
  --from-literal=KUBEIQ_SECRET_KEY="fernet:$(key .kubeiq-secret.key)" \
  --from-literal=KUBEIQ_MASTER_KEY="$(key .kubeiq-master-key)"
```

## Working on the Chart

`make check-chart` lints it, renders it with every file in `ci/` and tests the result. After changing
`deploy/Caddyfile` or `deploy/rbac`, run `make sync-chart`.
