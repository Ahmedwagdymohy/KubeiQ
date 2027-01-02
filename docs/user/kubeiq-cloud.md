# KubeiQ Cloud

KubeiQ Cloud is KubeiQ run for you: the same product, at your own address, with nothing to
install but the Agent in your clusters. This page says what is different from a KubeiQ on your
own server.

## What you get

- Your own KubeiQ at `https://<your name>.<cloud domain>`. It has its own database and its own
  encryption key, and is not shared with any other customer.
- An admin account for the email you gave. The first password is sent to you once; change it at
  your first sign-in (**Settings**, **Account**) and turn on two-factor sign-in.
- Upgrades and daily backups are done for you.

## Connecting clusters

Use the **Agent**. In **Settings**, **Clusters**, **Add Cluster** it is the first choice:

1. Give the cluster a name and choose **Agent**.
2. Run the one `kubectl apply` line it shows, on a machine that can reach the cluster.
3. The cluster appears within a minute.

The Agent connects out from your cluster to your KubeiQ over HTTPS. Nothing is opened into your
network, it works for private clusters, and KubeiQ stores no credential of your cluster. It reads
only, and it cannot read Secrets. See [Connect Clusters](connect-clusters.md) for the Agent's
role, the changes role and how to remove it.

**Command** and **Token** also work, for clusters whose API server has a public address.

| On your own server | On KubeiQ Cloud |
|---|---|
| Kubeconfig file upload | Not available. Use the Agent |
| GKE, EKS, AKS through the machine's cloud identity | Not available. Use the Agent |
| A cluster with a private API server by command or token | Use the Agent |

## Addresses must be public

KubeiQ Cloud runs outside your network, so everything you point it at must be reachable from the
internet: the AI model's endpoint, your identity provider (OIDC, SAML, LDAP), a mail server for
email alerts, webhooks. A private address is refused with a message that says so.

- **AI model:** any provider with a public endpoint, with your own key. A model inside your
  network (Ollama on a private address) cannot be used, and AWS Bedrock is not offered. If you
  need either, run KubeiQ on your own server.
- **Alerts:** Slack, Teams, Discord, PagerDuty and public webhooks work as usual. A webhook
  address must be `https://`.
- **Clusters by command or token:** the API server needs a certificate that matches its address
  (give the cluster's CA). `insecure-skip-tls-verify`, `tls-server-name` and plain `http://` are
  refused. The Agent needs none of this.
- **Security scans** read images from public registries over HTTPS on port 443. Images in a
  registry on a private address or another port are listed as not scanned.
- **Log sources, MCP sources and Git hosts:** a log store, an MCP server or your own GitHub
  Enterprise or GitLab must have a public address. One inside your network is refused when you
  save or test it.

## Your plan

The plan is set for you. **Settings**, **License** shows it; there is no license key to enter.

## The master key

A KubeiQ on your own server has a master key that signs in as `admin`. On KubeiQ Cloud that key is
held by the operator and used for support and incidents only. When it is used you see a sign-in by
`admin` in **Settings**, **Activity**. If you lose access to your account, or every admin loses
their second factor, write to support.

**Settings**, **Danger Zone**, **Reset** keeps the admin who runs it, so you cannot lock yourself
out.

## Leaving

Remove the Agent from your clusters, export any incident reports you want to keep
([Incident Reports](incident-reports.md)), and ask support to delete your KubeiQ. You can move to
your own server at any time: it is the same software, and support can hand you a backup of your
database with its key.
