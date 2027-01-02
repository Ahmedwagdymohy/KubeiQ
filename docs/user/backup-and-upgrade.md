# Backup and Upgrade

What to keep safe, how to move to a new version, and what changes when you come from 0.3.0.

This page is for Docker Compose. For the Helm chart, see "Back Up" and "Upgrade" in
[Install on Kubernetes](helm.md).

## What to Back Up

| What | Where | Why |
|------|-------|-----|
| The database | The `postgres` service (volume `kubeiq-postgres`) | Users, projects, settings, saved clusters, investigations, incidents, the activity log |
| The app settings file | `~/kubeiq/backend/.env` | Holds `KUBEIQ_SECRET_KEY` and `KUBEIQ_MASTER_KEY` |
| The deployment settings file | `~/kubeiq/.env` | Holds `POSTGRES_PASSWORD`, the port and the domain |
| The data directory | `/data` in the `backend` container (volume `kubeiq-data`) | Holds the generated key files when the keys are **not** in `backend/.env` |

**The encryption key matters most.** Saved AI keys, kubeconfigs, cluster tokens, channel
credentials, the Google client secret and the license key are encrypted with it. A database restored
without the same key cannot decrypt any of them, and they have to be entered again. Two-factor
secrets are encrypted with it too: without the key, people sign in with a backup code or an admin
resets it.

Where the key is depends on the install:

- **The installer** writes `KUBEIQ_SECRET_KEY` into `backend/.env`. Back up that file.
- **Docker Compose by hand without `KUBEIQ_SECRET_KEY`**: KubeiQ generates
  `/data/.kubeiq-secret.key` (and `/data/.kubeiq-master-key`) on first start. Back up the data
  directory.

The proxy's volume (`kubeiq-caddy`) holds the HTTPS certificate. It needs no backup: the proxy
requests a new one.

### Back Up

```bash
cd ~/kubeiq
docker compose exec -T postgres pg_dump -U kubeiq kubeiq | gzip > kubeiq-$(date +%F).sql.gz
cp .env /path/to/backups/compose.env
cp backend/.env /path/to/backups/backend.env
```

Both files are named `.env`, so give the copies different names.

When the keys live in the data directory, copy it too:

```bash
docker compose cp backend:/data /path/to/backups/kubeiq-data
```

Store the backups like you store other credentials: the env files hold the master key and the
key that decrypts everything else.

If you use your own Postgres (`KUBEIQ_DATABASE_URL`), back it up with your usual tooling.

### Restore

On a machine with the same version installed and stopped:

```bash
cd ~/kubeiq
docker compose down
cp /path/to/backups/compose.env .env
cp /path/to/backups/backend.env backend/.env
docker compose up -d postgres
gunzip -c /path/to/backups/kubeiq-<date>.sql.gz | docker compose exec -T postgres psql -U kubeiq kubeiq
docker compose up -d
```

The dump restores into an empty database. If the `kubeiq-postgres` volume already holds data
from another install, remove that install first (see "Uninstall" in [Install](install.md)).
The Postgres password is fixed when the volume is first created, so the `.env` you restore must
be in place before the first `docker compose up`.

## Upgrade

1. Take a backup, as above.
2. Run the installer again. It updates the checkout, pulls the new images and restarts the
   stack. Your env files, keys, port and domain are kept.

   ```bash
   export KUBEIQ_REF=v0.7.0
   curl -fsSL https://raw.githubusercontent.com/Ahmedwagdymohy/KubeiQ/main/deploy/install.sh | sh
   ```

   Without `KUBEIQ_REF` you get `main`, the latest release.
3. Database migrations run when the API starts. Nothing to run by hand. The API reports ready
   only after they finish, and logs `Database schema is up to date`.
4. Sign in and check **Settings › About** for the **Version**.

For an install made by hand: `git pull` (or check out the tag), then
`docker compose pull && docker compose up -d`, or `docker compose up -d --build` to build
locally.

Read the [changelog](../../CHANGELOG.md) before a major or minor upgrade.

## Upgrading from 0.6

Back up first. The upgrade adds many tables, and going back to 0.6 needs that backup. Existing data is kept.

- **`KUBEIQ_CORS_ORIGINS`.** If you set it, it may hold only full origins such as
  `https://tools.example.com`. KubeiQ does not start with `*` or `null` in it. If you never set it, there is
  nothing to do.
- **`KUBEIQ_PRODUCTS`.** If you listed products, add `cost` and `upgrades` to get Cluster Cost and Upgrade
  Advisor. If it is empty, both are on.
- **The read-only role.** KubeiQ now also reads Argo CD, Flux, policy and add-on objects. To see them,
  re-apply the role with the connect command from the cluster's **Connection** tab. Without it those pages say
  what they could not read, and everything else works as before.
- **Automatic fixes, the chat bot, Git, log and MCP sources** are off until an admin sets them up.

## Upgrading from 0.5

Nothing has to be done before or after the upgrade. It adds one table, for clusters connected through
the KubeiQ Agent. Going back to 0.5 needs the backup from before the upgrade.

## Upgrading from 0.4

Nothing has to be done before the upgrade. Migrations run at startup, and existing data and settings
are kept. The saved AI model becomes the first entry under **Settings › AI Model**. After the upgrade:

- **Apply the read-only role again** on connected clusters. The new rules let KubeiQ see earlier
  versions of StatefulSets and DaemonSets, GRPCRoutes, and the policies of Calico, Cilium, Istio and
  Gatekeeper. Without them everything else works and those parts stay empty. Secrets are still not in
  the role.

  ```bash
  kubectl apply -f https://raw.githubusercontent.com/Ahmedwagdymohy/KubeiQ/main/deploy/rbac/kubeiq-readonly.yaml
  ```
- **Cluster Security downloads its scanners** on the first scan: Trivy, Kubescape and Trivy's
  vulnerability database. It needs internet access for that. If you do not want this product, set
  `KUBEIQ_PRODUCTS=doctor,map,manager` in `backend/.env`.
- **Notifications about new security findings** are on if you never saved notification rules. If you
  did, turn them on under **Settings › Notifications**.
- **Still off until an admin turns them on:** Apply Fix (part of Cluster Changes), public report links,
  registry lookup, the AI sentence in alerts and required two-factor sign-in.
- **API clients that sign in with a password:** the sign-in answers 202 for a user with two-factor
  sign-in on. Use an API token instead.
- **Your own copy of `deploy/Caddyfile`:** take the changes from the new one.

Going back to 0.4 needs the backup from before the upgrade: 0.4 does not know the new tables.

## Upgrading from 0.3.0

Nothing has to be done before the upgrade. After it, check these.

### Migrations Run at Startup

0.4.0 adds tables (incidents, alert state, model usage, cluster settings, usage history, the
assistant's conversations and others). They are created on the first start. Existing data is
kept.

### Watch Is On, and Alerts Come from It

Watch starts scanning every cluster in a project every 5 minutes, with rules only. It calls no
model unless you turn that on. See [Watch and Alerts](watch-and-alerts.md).

Notifications are new in 0.4.0: nothing is sent until you add a channel. If you ran a build
from `staging` between the releases, note the change: the alert for a failing workload now
comes from Watch's incidents and carries the root cause, the fix command and since when, and a
"Resolved" message follows. It used to be a check on pods.

### Uploaded Kubeconfigs Can No Longer Run Programs

0.3.0 accepted an uploaded kubeconfig that logs in through `exec` or an `auth-provider`, or that
points to files, and showed a warning. 0.4.0 refuses such a file on upload, and removes those
fields from stored files every time they are used.

A cluster saved that way in 0.3.0 therefore loses its login and shows **No access** or an
authentication error after the upgrade. Connect it again with the connect command, which creates
a read-only token instead: **Settings › Clusters**, edit the cluster, **Connection**,
**Replace Credentials**. The new connection takes the old one's place in its projects. See
[Connect Clusters](connect-clusters.md).

Contexts of the server's own kubeconfig (`~/.kube/config`) are not uploaded files and are not
changed by this.

### Webhooks to Private Addresses

Notification channels cannot reach loopback or cloud metadata addresses at all, and cannot reach
private network addresses unless you allow it. If your chat or webhook receiver is inside your
network, add this to `~/kubeiq/backend/.env` and recreate the API container:

```bash
KUBEIQ_ALLOW_PRIVATE_WEBHOOKS=true
```

```bash
cd ~/kubeiq && docker compose up -d --force-recreate backend
```

### Re-Apply the Read-Only Role (Optional)

The read-only role gained rules since 0.3.0. A cluster connected with 0.3.0 keeps working with
the old role; the features that need the new rules stay empty there until you apply it again:

| New rule | Used for |
|----------|----------|
| Node and pod metrics (`metrics.k8s.io`) | CPU and memory numbers |
| The remaining built-in kinds: PersistentVolumes, ServiceAccounts, ResourceQuotas, LimitRanges, NetworkPolicies, StorageClasses, RBAC roles and bindings and others | Cluster Manager lists, and the quota, LimitRange and storage detectors |
| Admission webhook configurations (`admissionregistration.k8s.io`) | Cluster Doctor names the configuration behind a failing webhook and builds the exact patch |
| cert-manager Certificates (`cert-manager.io`) | Certificate expiry findings. Read from the Certificate's status; the Secret is never read |

Secrets are still not in the role. Apply it with kubectl:

```bash
kubectl apply -f https://raw.githubusercontent.com/Ahmedwagdymohy/KubeiQ/main/deploy/rbac/kubeiq-readonly.yaml
```

or run the connect command for the cluster again, which applies the same file.

Where cluster changes are on, apply the changes role again as well: the actions added in 0.4.0
(edit and create from YAML, drain, the terminal and files) need rules the 0.3.0 role did not
have.

```bash
kubectl apply -f https://raw.githubusercontent.com/Ahmedwagdymohy/KubeiQ/main/deploy/rbac/kubeiq-changes.yaml
```

### Worth a Look After Upgrading

- **Settings › AI Model**: set a daily token or cost budget if you use a paid model.
- **Settings › Notifications**: add a channel and review **When to Alert**.
- **Settings › Clusters**: label production clusters `production`, so changes there ask for the
  cluster's name. See [Cluster Changes](cluster-changes.md).
