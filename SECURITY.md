# Security Policy

KubeiQ connects to Kubernetes clusters and can be given a model API key, so we treat security
reports as the most important kind of bug report.

## Supported Versions

Security fixes go into the latest release. Upgrade to it before reporting, if you can: the
problem may already be fixed. See the [changelog](CHANGELOG.md) for what each version changed and
[Backup and Upgrade](docs/user/backup-and-upgrade.md) for how to upgrade.

| Version | Supported |
|---------|-----------|
| The latest release | Yes |
| Older releases | No. Upgrade to the latest release |

## Reporting a Vulnerability

**Do not open a public issue for a security problem.**

Report it privately through GitHub: on the
[repository](https://github.com/Ahmedwagdymohy/KubeiQ), open the **Security** tab and choose
**Report a vulnerability**, or go straight to
<https://github.com/Ahmedwagdymohy/KubeiQ/security/advisories/new>. The report is visible only
to you and the maintainers.

### What to Include

- The KubeiQ version (**Settings › About**) and how it is installed (the installer, Docker
  Compose by hand, a development checkout)
- What an attacker can do, and what they need first: no account, a viewer, an editor, an admin,
  access to a connected cluster, or control of something KubeiQ reads (a log line, an event, a
  kubeconfig)
- Steps to reproduce, with the smallest example you can make
- Whether an AI model was configured, and which provider, if it matters
- Any fix or mitigation you have in mind

Leave real secrets, tokens and cluster addresses out of the report. Use placeholders.

### What to Expect

- We acknowledge the report in the advisory.
- We confirm the problem, or explain why we see it differently, and keep you informed in the
  advisory while we work on it.
- We fix it in a new release and describe it under "Security" in the changelog.
- We credit you in the advisory and the changelog, unless you prefer not to be named.

Please give us the chance to release a fix before you publish details.

### In Scope

The code in this repository: the API and app (`backend/`, `frontend/`), the install, uninstall
and connect scripts and the RBAC manifests (`deploy/`), and the published images.

Examples of what we want to hear about: reading a Secret value through KubeiQ; a user seeing or
changing a cluster or namespace outside their projects; a cluster change that is not confirmed,
not limited to editors or not recorded; a secret reaching a model unmasked in a way the masking
should catch; anything that makes the KubeiQ server run a command or read a file it should not;
a way around sign-in.

Out of scope: the intentionally broken workloads in `examples/`, problems that need an attacker
who is already an admin of KubeiQ or of the server it runs on, and vulnerabilities in a
dependency that KubeiQ's use of it does not expose (report those upstream).

## Security Model

A short summary of what KubeiQ does to stay safe to run. The user guide in
[`docs/user/`](docs/user/README.md) has the details.

- **Read-only by default.** KubeiQ needs only `get`, `list` and `watch`. The role it asks for is
  [`deploy/rbac/kubeiq-readonly.yaml`](deploy/rbac/kubeiq-readonly.yaml), created by the connect
  command with a ServiceAccount of its own; KubeiQ never gets your credentials. See
  [Connect Clusters](docs/user/connect-clusters.md).
- **Secrets as metadata only.** The read-only role does not include Secrets, and where KubeiQ
  lists them it asks for metadata only, so values never leave the API server.
- **Changes are opt-in.** Cluster Manager's changes are off until an admin turns them on. They
  are limited to admins and project editors, confirmed in the app, need a second role in the
  cluster, and production clusters ask for their name. Every attempt is recorded, refused ones
  too. See [Cluster Changes](docs/user/cluster-changes.md).
- **Masking before any model.** Logs and evidence are masked when collected, and every message
  is masked again at the single place where KubeiQ calls a model. Evidence is bounded: KubeiQ
  never sends a whole cluster. The model is optional, its tools are read-only, and it can be a
  local one. See [AI Model](docs/user/ai-model.md).
- **Access by project.** Users see only the clusters and namespaces of their projects, as viewer
  or editor. Every API route checks it, and scans, the incident chat and the assistant stay
  inside the namespaces the user may read. See
  [Users and Projects](docs/user/users-and-projects.md).
- **Invite only.** Nobody can sign in unless an admin allowed them. Sign in with Google verifies
  the ID token on the server and never creates an account. See
  [Sign In with Google](docs/user/google-sign-in.md).
- **Sessions.** Passwords are stored as scrypt hashes. Sessions last 7 days, in an HttpOnly
  cookie that is marked Secure over HTTPS. Failed sign-ins are limited per user name and
  recorded.
- **Two-factor sign-in.** Users with a password can add codes from an authenticator app, and an
  admin can require it. Codes work once, wrong ones are limited per user, the secret is encrypted
  and backup codes are stored as hashes. The master key never asks for a code: protect it. See
  [Users and Projects](docs/user/users-and-projects.md#two-factor-sign-in).
- **API tokens only read.** A personal token acts as its user within their projects, is stored as
  a hash, and cannot change a cluster, settings, users or tokens. The MCP server accepts nothing
  else, masks secrets in its answers and marks them as untrusted data. See
  [API Tokens and MCP](docs/user/mcp.md).
- **Encrypted settings.** Model keys, uploaded kubeconfigs, cluster tokens, channel credentials
  and the Google client secret are encrypted at rest and are write-only: the API returns only
  whether a value is set (for keys, with their last four characters). See
  [Backup and Upgrade](docs/user/backup-and-upgrade.md) for the encryption key.
- **Uploaded manifests are checked in isolation.** The scanner has no network, sees only the uploaded
  files and has limits on time and memory; when the server cannot set that up, it does not start.
  Files are deleted after the check and never sent to a model. See
  [Cluster Security](docs/user/cluster-security.md#check-manifests).
- **Registry logins go to their registry.** They are encrypted, write-only and given only to the image
  scan, only for the host they were saved for. KubeiQ never reads the pull Secrets in a cluster.
- **Kubeconfigs cannot run programs.** An uploaded kubeconfig that logs in through `exec` or an
  `auth-provider`, or that points to files on disk, is refused, and those fields are removed
  before any stored file is used.
- **Outbound requests are limited.** Notification webhooks cannot reach loopback or cloud
  metadata addresses, cannot reach private networks unless you allow it, and do not follow
  redirects. See [Watch and Alerts](docs/user/watch-and-alerts.md).
- **Audit.** Sign-ins, settings and access changes, every cluster change and every terminal
  session are in **Settings › Activity**.
- **One entry point.** In the Compose install only the proxy is published. The API and the
  database are not reachable from outside, and TLS to clusters is always verified.

KubeiQ's own secrets (the master key, the encryption key, the database password) are generated
at install into files only the installing user can read. Protect that server as you would any
system that holds cluster credentials.
