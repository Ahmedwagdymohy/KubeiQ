# Install

KubeiQ is one install: the app, the API, a Postgres database and a proxy, started with Docker
Compose. Every product (Cluster Doctor, Cluster Map, Cluster Manager, Insights, the assistant) is
included.

To run it inside a Kubernetes cluster instead, see [Install on Kubernetes](helm.md).

## Requirements

- Docker with Compose v2 (`docker compose version` works), and Docker running
- git
- A machine that can reach the API servers of the clusters you want to read
- Optional: a kubeconfig in `~/.kube`. KubeiQ mounts that directory read-only and lists its
  contexts. You can also connect clusters later, see [Connect Clusters](connect-clusters.md)

No AI model is needed. See [AI Model](ai-model.md) to add one.

## The One-Line Installer

```bash
curl -fsSL https://raw.githubusercontent.com/Ahmedwagdymohy/KubeiQ/main/deploy/install.sh | sh
```

What it does, in order:

1. Checks for git, Docker, Compose v2 and a running Docker daemon.
2. Clones KubeiQ into `~/kubeiq`. If that directory is already a KubeiQ install, it updates it.
3. Creates `~/kubeiq/backend/.env` from `backend/.env.example` and writes two generated values
   into it: `KUBEIQ_SECRET_KEY` (encrypts saved AI keys and kubeconfigs) and `KUBEIQ_MASTER_KEY`
   (the admin sign-in). Existing values are kept.
4. Creates `~/kubeiq/.env` with a generated `POSTGRES_PASSWORD`, the port, the domain, the image
   version, and your user and group id, so the API can read your `~/.kube/config`.
5. Pulls the published images. When there are none for the version you asked for, it builds
   them locally, which takes a few minutes the first time.
6. Starts the stack and waits until the API answers.
7. If a Docker network named `minikube` exists, joins KubeiQ to it so it can reach that cluster.
8. Prints the address, the user name `admin` and the master key.

Both env files are readable only by you (`chmod 600`).

### Options

Set these before running the installer:

| Variable | Purpose | Default |
|----------|---------|---------|
| `KUBEIQ_DIR` | Install directory | `~/kubeiq` |
| `KUBEIQ_REF` | Git branch or tag to install | `main` |
| `KUBEIQ_PORT` | Port for the app | `3000` |
| `KUBEIQ_DOMAIN` | A domain pointing at this server: HTTPS on ports 80 and 443 | none, plain HTTP |

```bash
export KUBEIQ_PORT=3001
curl -fsSL https://raw.githubusercontent.com/Ahmedwagdymohy/KubeiQ/main/deploy/install.sh | sh
```

The port and the domain are saved in `~/kubeiq/.env`, so later runs keep them.

## First Sign-In

1. Open `http://localhost:3000`, or the server's address from another machine.
2. Enter **Username** `admin` and, as **Password**, the master key the installer printed.
3. The first sign-in opens the welcome setup: create a project, then add its clusters.
4. Open **Cluster Doctor**, pick a cluster and a namespace, and run an investigation.

The free plan has no limit on users and includes 1 project and 5 clusters. See
[Users and Projects](users-and-projects.md).

## Where the Master Key Is

| Install | Location |
|---------|----------|
| The installer | `KUBEIQ_MASTER_KEY` in `~/kubeiq/backend/.env` |
| Docker Compose by hand, no `KUBEIQ_MASTER_KEY` set | `/data/.kubeiq-master-key` inside the `backend` container (the `kubeiq-data` volume), generated on first start |
| Development, outside Docker | `backend/.kubeiq-master-key` |
| Helm | `kubectl -n kubeiq-system exec kubeiq-0 -c backend -- cat /data/.kubeiq-master-key` |

The master key signs in the built-in admin and is also accepted as an API key
(`Authorization: Bearer <master-key>`). Treat it like a root password. To change it, set
`KUBEIQ_MASTER_KEY` in `backend/.env` and recreate the API container:

```bash
cd ~/kubeiq && docker compose up -d --force-recreate backend
```

## HTTPS with a Domain

Point a DNS record at the server, open ports 80 and 443, then:

```bash
export KUBEIQ_DOMAIN=kubeiq.example.com
curl -fsSL https://raw.githubusercontent.com/Ahmedwagdymohy/KubeiQ/main/deploy/install.sh | sh
```

The proxy (Caddy) requests a Let's Encrypt certificate for the domain and serves the app and the
API on one origin. The API and the database are not published on the host. With a domain the
installer sets the ports to 80 and 443 whatever `KUBEIQ_PORT` says.

The certificate can take a moment after the first start. The installer checks the API from
inside the stack, so it finishes before the certificate is ready.

## Pinning a Version

```bash
export KUBEIQ_REF=v0.6.0
curl -fsSL https://raw.githubusercontent.com/Ahmedwagdymohy/KubeiQ/main/deploy/install.sh | sh
```

`KUBEIQ_REF` is a git tag or branch. The installer checks out that ref and pulls the images with
the matching tag (`v0.6.0` pulls images tagged `0.6.0`). Without it you get `main`, the latest
release.

## Docker Compose by Hand

Use this when you want to read the files before running anything.

```bash
git clone https://github.com/Ahmedwagdymohy/KubeiQ.git
cd KubeiQ
cp backend/.env.example backend/.env
```

In `backend/.env`, set at least:

| Variable | Why |
|----------|-----|
| `KUBEIQ_SECRET_KEY` | A long random string. Encrypts saved AI keys and kubeconfigs. Never change it afterwards |
| `KUBEIQ_MASTER_KEY` | The admin password. Left empty, one is generated into the data volume |

Create `.env` next to `docker-compose.yml`:

```bash
POSTGRES_PASSWORD=<a-long-random-password>
KUBEIQ_PORT=3000
KUBEIQ_UID=<output of: id -u>
KUBEIQ_GID=<output of: id -g>
```

`KUBEIQ_UID` and `KUBEIQ_GID` make the API run as you, so it can read `~/.kube/config`. Without
them it runs as uid 10001 and a kubeconfig that only its owner may read is not readable. Then:

```bash
docker compose up --build
```

To pull published images instead of building, set `KUBEIQ_VERSION` in `.env` (for example
`0.6.0`) and run `docker compose pull && docker compose up -d`.

Other settings Compose reads from `.env`: `KUBEIQ_DOMAIN`, `KUBEIQ_HTTPS_PORT`,
`KUBEIQ_DATABASE_URL` (your own Postgres instead of the bundled one) and `KUBECONFIG_DIR` (a
directory other than `~/.kube`).

## Choose Products

KubeiQ comes with four products, and all of them are on. To run only some, name them in
`backend/.env` (`~/kubeiq/backend/.env` with the installer), separated by commas:

```bash
KUBEIQ_PRODUCTS=manager,map
```

| Name | Product |
|------|---------|
| `doctor` | Cluster Doctor |
| `map` | Cluster Map |
| `manager` | Cluster Manager |
| `security` | Cluster Security |

Then recreate the API container:

```bash
cd ~/kubeiq && docker compose up -d --force-recreate backend
```

A product that is not in the list is gone from the app, the API and [MCP](mcp.md), and it does no work in the
background. Its page says that it is not turned on. Overview, Timeline and Pod Distribution are
always there. Nothing is deleted: add the name again and everything is back.

Some things change elsewhere:

- Without Cluster Doctor, [Alert Intake](alert-intake.md) lists alerts but does not look for their
  cause. [Watch](watch-and-alerts.md) goes on. Public links to reports still open, and no new ones
  can be made.
- Without Cluster Security, scheduled scans do not run, alerts from Falco show only under **Alert
  Intake**, and Cluster Manager does not offer **Check Security**.
- Without Cluster Manager, the search finds pages and settings but not the objects in a cluster.

With a name KubeiQ does not know, it does not start. The log says which one and lists the valid ones.

## Day to Day

| Task | Command |
|------|---------|
| Logs | `cd ~/kubeiq && docker compose logs -f` |
| Stop | `cd ~/kubeiq && docker compose down` |
| Start again | `cd ~/kubeiq && docker compose up -d` |
| Update | Run the installer again, see [Backup and Upgrade](backup-and-upgrade.md) |

## Uninstall

```bash
curl -fsSL https://raw.githubusercontent.com/Ahmedwagdymohy/KubeiQ/main/deploy/uninstall.sh | sh
```

It lists what it will remove and asks first. It removes KubeiQ's containers, its Docker network,
its volumes (the database and generated keys), its own images and the install directory. It keeps
the shared `postgres` and `caddy` images, your `~/.kube` and your clusters.

| Option | Effect |
|--------|--------|
| `--dry-run` | Only print what would be removed |
| `--keep-data` | Keep the volumes and the install directory; running the installer again brings KubeiQ back as it was |
| `--yes` | Do not ask for confirmation |

Pass options after `sh -s --`, for example `... | sh -s -- --dry-run`. Set `KUBEIQ_DIR` when you
installed somewhere other than `~/kubeiq`.

The read-only access KubeiQ has in a connected cluster stays until you remove it there:

```bash
curl -fsSL https://raw.githubusercontent.com/Ahmedwagdymohy/KubeiQ/main/deploy/connect.sh \
  | sh -s -- --remove --context <context>
```

## What Can Go Wrong

| Message | Cause and fix |
|---------|---------------|
| `Docker is not running` | Start Docker and run the installer again |
| `Docker Compose v2 is required` | Install the Compose plugin; the old `docker-compose` binary is not enough |
| `... exists and is not a KubeiQ install` | The install directory holds something else. Set `KUBEIQ_DIR` to another path |
| `KubeiQ did not start` | The API did not answer within two minutes. Read `cd ~/kubeiq && docker compose logs backend` |
| `KUBEIQ_PRODUCTS has unknown products: ...` in the backend log | A name in `KUBEIQ_PRODUCTS` is misspelled. Use `doctor`, `map`, `manager`, `security` or `upgrades`, or leave it empty |
| Docker reports that the port is already allocated | Something else uses the port. Set `KUBEIQ_PORT` to a free one and run the installer again |
| The page does not load over HTTPS | DNS must point at the server and ports 80 and 443 must be open for the certificate. `docker compose logs proxy` shows why it was refused |
