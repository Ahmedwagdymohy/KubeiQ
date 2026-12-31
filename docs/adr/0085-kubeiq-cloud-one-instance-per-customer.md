# 0085 — KubeiQ Cloud: one KubeiQ per customer, and hosted mode

- **Status:** Accepted
- **Date:** 2026-12-31
- **Builds on:** ADR 0002 (`org_id` everywhere), ADR 0008 (master key), ADR 0010 (one origin
  behind a proxy), ADR 0017 (the Agent dials out), ADR 0020 (license keys)

## Context
The founder decided to offer a hosted KubeiQ. The audit in `docs/cloud/readiness.md` asked whether
today's code can hold several customers. It cannot: `org_id` is a column on every table and
nothing sets or checks it, there is one master key, one encryption key, one cluster registry and
one API process (the Agent's tunnel lives in the process that accepted it, ADR 0017). Making one
KubeiQ safe for many customers touches every query in every module, and one missed filter is a
leak between customers.

The person running this is one founder. A first paying customer may arrive any week. What that
customer needs is their KubeiQ, reachable, backed up, and isolated from everyone else. What the
founder needs is to say yes without a rewrite, and to sleep.

The same audit found that a KubeiQ on *our* server has a problem a self-hosted one does not:
features that let an admin name an address (AI endpoints, cluster API servers, identity providers,
mail servers) or that use the machine's own identity (GKE/EKS/AKS, Bedrock, the server's
kubeconfig) reach into the network around the server. For a self-hosted install that network is
the customer's. For a hosted one it is ours.

## Decision
1. **One KubeiQ per customer.** Each customer gets their own containers (or pod), their own
   Postgres database, their own encryption key and master key, their own data volume and their own
   address `<name>.<cloud domain>` with its own certificate. Nothing is shared between customers
   but the host, the proxy in front and the images. The isolation is the operating system's and
   the network's, which are already trusted, not a new filter in our code.
2. **Clusters connect through the Agent** (ADR 0017): the customer's cluster dials out to their
   address, and KubeiQ stores hashes, no credentials. The connect command and tokens stay for API
   servers that have a public address. Nothing else is offered.
3. **Hosted mode** (`KUBEIQ_HOSTED=true`, `core/hosted.py`) is what makes an instance safe on our
   server. It is a setting of the open-source core, not of `ee/`: it only removes things.
   - Refuses to start without `KUBEIQ_SECRET_KEY` and `KUBEIQ_MASTER_KEY`.
   - Cluster sources: uploaded (for the connect command), token, Agent. Never the server's
     kubeconfig, never GKE/EKS/AKS through the machine's identity, never the cluster KubeiQ runs
     in. Kubeconfig upload and the cloud settings answer 403.
   - Every address an admin names must lead to the public internet only: cluster API servers, AI
     endpoints, identity providers, mail servers. `KUBEIQ_ALLOW_PRIVATE_WEBHOOKS` is forced off.
     AWS Bedrock, which signs as the server, is not offered.
   - The license routes are closed: the plan is `KUBEIQ_LICENSE_KEY`, set by us.
   - Cookies are always `Secure`; the app says nothing about a master key or the server's files.
     `Me.hosted` and the sign-in options tell the app.
   - A cluster's API server is called over HTTPS with its certificate checked, never through a
     redirect, and every new connection goes to an address that was just checked to be public
     (`clusters/public_only.py`). The scanners KubeiQ starts go out through a gate that allows
     public HTTPS only (`core/egress_gate.py`). Webhooks and OpenID Connect calls are sent to
     the address that was checked.
   - A connection to an AI provider without a key of its own never uses a key from the
     server's environment.
4. **The network refuses what the app might miss.** A check before a call is not the call (DNS can
   answer differently the second time), and the security scanners are separate programs. So the
   hosting network drops traffic from customers' instances to private, link-local and metadata
   addresses: `deploy/cloud/egress-firewall` on a Compose host, a NetworkPolicy on Kubernetes.
   Hosting without it is not possible: the commands that start a customer's KubeiQ ask from
   inside its container whether a private address can be reached, and stop it when it can. On a
   Compose host a systemd unit applies the rules before Docker starts.
5. **The master key is ours.** The customer's first admin is an ordinary admin user, created when
   the instance is made. We use the master key for support and incidents only, with a reason
   written to `access.log`; the customer sees the sign-in in their activity log. A workspace reset
   keeps the admin who asked for it.
6. **Two targets, one set of commands** in `deploy/cloud`: `setup-host`, `provision-tenant`,
   `upgrade-tenant`, `backup-tenant`, `restore-tenant`, `suspend-tenant`, `resume-tenant`,
   `delete-tenant`, `purge-backups`, `list-tenants`, `check-tenants`, `support-access`.
   - **Compose** on one VM: three containers per customer with memory, CPU and process limits, no
     published ports, a private network from a known pool, and one Caddy that gets a certificate
     per address. The cheapest start.
   - **Kubernetes**: a namespace per customer, the Helm chart (ADR 0028) with
     `cluster.enabled: false`, the "restricted" pod standard, a quota and the NetworkPolicy.
   Customer state and secrets live under `KUBEIQ_CLOUD_HOME`, never in the repository. A backup is
   the database dump plus the keys that read it, encrypted with a passphrase. A backup moves a
   customer between hosts and between targets.
7. **Deleting is deliberate.** `delete-tenant` asks for the name to be typed, takes a final backup
   and only then removes anything. `purge-backups` ends the retention.
8. **Provisioning checks what it hands over.** It asks the running KubeiQ whether it is in hosted
   mode and stops it if not, so an old image can never be given to a customer by mistake.

## Considered
- **True multi-tenancy now.** Cheapest per customer (one process, one database), but weeks of
  work, the highest risk there is (data leaking between customers), and it does not fit the
  one-process Agent design without the Redis broker. Not before there are enough customers for the
  cost of instances to matter.
- **A shared Postgres server with a database and a role per customer.** Saves about 60 MiB of
  memory each and one container. Rejected for now: a shared server is a shared failure and a
  shared upgrade, and "your own database" is easier to explain and to delete. The Compose file
  takes `KUBEIQ_DATABASE_URL`, so this stays possible.
- **A hosted-mode flag in `ee/`.** It removes capabilities and adds none, and core code makes the
  calls it guards. Anyone who hosts KubeiQ for others should have it.
- **Sending all outgoing traffic through a filtering proxy** in place of firewall rules. It would
  close the DNS gap in one place, but the Kubernetes client, `smtplib`, `ldap3` and the scanners do
  not all honour a proxy setting.

## Consequences
- A customer costs a fixed amount of memory (about 350 MiB idle, limits of 3.5 GiB) whether they
  use it or not. A 16 GiB VM holds roughly 10 to 15 small customers; the runbook has the estimate.
- Upgrades are per customer, so they can be staged (our own instance first), and one customer's
  outage is one customer's.
- An upgrade or restart is about a minute of downtime for that customer. Agents reconnect.
- We hold every customer's keys and can read their data. The data handling summary says so.
- Clusters whose API server is private connect with the Agent only. Kubeconfig upload, cloud
  identity and Bedrock do not exist on Cloud; the website must not promise them there.
- No billing, sign-up or self-service: a person runs `provision-tenant`. That is right for the
  first customers and wrong for the hundredth.

## Later: what true multi-tenancy would still need
In the order it would have to be built, each with tests that try to cross the boundary:
1. An organisation on the session and the `Principal`, resolved from the address, and passed to
   every repository function in place of the `DEFAULT_ORG` default; a test that fails when a query
   on a table with `org_id` does not filter on it (Postgres row-level security as a second lock).
2. Per-organisation encryption keys (a key per organisation wrapped by a server key), and no
   master key: operator access through a separate, audited support role.
3. The cluster registry, the token and Agent sources and the Agent hub keyed by organisation;
   cluster IDs that cannot be guessed across organisations.
4. Background work per organisation: Watch, alerts, usage samples, scheduled scans, alert intake,
   each with its own schedule, AI budget and limits, and fair scheduling between them.
5. Per-organisation limits: requests, investigations at once, scanner CPU, memory and disk;
   scanners in their own sandboxes with their own caches.
6. More than one API process: the Redis broker for Agent tunnels and live streams (ADR 0017).
7. Hosted mode's rules stay, per organisation.
8. Sign-up, billing and plan changes without a person.
Moving a customer from their own instance into a shared one is then a data migration that sets
their `org_id`. The columns are already there.
