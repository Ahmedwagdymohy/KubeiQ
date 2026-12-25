# Users and Projects

Who can sign in, and what each person can see and change. Users, projects and their limits are
managed by admins under **Settings**.

## The Master Key Admin

Every install has a built-in admin: user name `admin`, password the master key. It cannot be
removed and has no password to change in the app. **Settings › Account** says so for this user.

- Where the key is: see "Where the Master Key Is" in [Install](install.md).
- API clients can send it as `Authorization: Bearer <master-key>` and act as this admin. For
  anything that only reads, use a [personal API token](mcp.md) instead.
- To change it, set `KUBEIQ_MASTER_KEY` in `~/kubeiq/backend/.env` and recreate the API
  container.

Keep it for setup and emergencies, and give people their own accounts.

## Users

Nobody can sign in unless an admin allowed them.

1. Open **Settings › Users**.
2. Under **Allow Someone**, enter the **Email**, pick a **Role** and, for editors and viewers,
   the **Project**. Select **Allow**.
3. With Sign in with Google off, KubeiQ creates a password and shows it once. Share it; the
   person can change it under **Settings › Account** (at least 8 characters). With Google on,
   there is no password, see [Sign In with Google](google-sign-in.md).

A user shows as **Invited** until the first sign-in, then with the time of the last one.

| Action on a user | Effect |
|------------------|--------|
| **Make Admin** / **Make User** | Changes between full access and project access |
| **Reset Password** (or **New Password** for an invited user) | Signs them out, revokes their API tokens and shows a new password once |
| **Copy Sign-In Link** | For Google users: the address to sign in at |
| **Revoke Invitation** | For someone who has not signed in yet |
| **Remove** | They lose access right away and are signed out |

### Roles

There are two account types, and two roles inside a project:

| Role | Sees | Changes |
|------|------|---------|
| **Admin** | Every cluster that is in a project, and all of Settings | Everything, including users, projects and clusters |
| **Editor** (in a project) | The project's clusters and namespaces | Cluster changes in that scope, when an admin has turned them on |
| **Viewer** (in a project) | The project's clusters and namespaces | Nothing in the cluster. Can run investigations |

A user who is not an admin sees only **Appearance**, **Account** and **API Tokens** in Settings.

Custom roles beyond viewer and editor are a planned paid feature.

### Sessions and Sign-In Limits

- A browser session lasts 7 days (`KUBEIQ_SESSION_DAYS`). The session cookie is HttpOnly, and
  marked Secure when KubeiQ is served over HTTPS.
- After 5 failed sign-ins for one user name within 5 minutes, further attempts are refused for
  a few minutes.
- Passwords are stored as scrypt hashes.
- Sign-ins, failed ones included, are in **Settings › Activity**.

## Projects

A project holds clusters and the people who may use them. KubeiQ shows only clusters that are in
a project.

1. Open **Settings › Projects** and select **Add Project** (the welcome setup creates the first
   one).
2. Enter a **Name** and, if you like, a **Description**.
3. Under **Clusters and namespaces**, choose a cluster. Leave the namespaces empty for **All
   namespaces**, or type the ones the project covers, for example `shop, payments`. Use
   **Add Cluster** for more.
4. Under **Members**, set each user to **No access**, **Viewer** or **Editor**.
5. Select **Add Project** (or **Save Project**).

How scope works:

- Every API request is checked against the user's projects. A user sees a cluster only when one
  of their projects includes it.
- A project limited to some namespaces gives access to those namespaces only. Cluster-wide
  resources such as nodes, and views across all namespaces, need a project that covers the
  cluster with **All namespaces**.
- Scans, the incident chat and the assistant stay inside the namespaces the user may read.
- Admins do not need to be members.

Deleting a project removes its members' access, and KubeiQ stops showing its clusters until
another project holds them. Nothing changes in the clusters.

## The Free Plan

| Limit | Free plan |
|-------|-----------|
| Users | 3, the built-in admin included |
| Projects | 1 |
| Clusters | 3, counted as distinct clusters across projects |

**Settings › License** shows the plan and a meter for each limit.

When a limit is reached:

- Adding a user or a project is refused with the limit and a link to the waitlist.
- A cluster beyond the limit still connects but stays outside the project until a place is free.
  Removing or hiding a cluster frees its place.

Watch, alerts, the assistant and the activity log are in every plan. Paid plans are not on sale
yet and have no prices. Pro is planned to raise the limits and add custom roles; Enterprise is
planned to add SSO (OIDC, LDAP, SAML), audit export and retention, per-team AI keys and managed
hosting. To ask for more, use **Join the Waitlist**, which opens
<https://kubeiq.pages.dev/pricing#waitlist>.

## License Key

A Pro or Enterprise license raises the limits. The key is a line of text that starts with `kql1`.

**This version accepts no license keys yet**, because paid plans are not on sale. The form below
appears in the first release that does.

1. Open **Settings › License** and paste the key under **New license key**. Line breaks from an
   email do not matter.
2. Select **Add License**. The page shows the plan, the customer, the limits with what you use, and
   the last day the license is valid.

Or set `KUBEIQ_LICENSE_KEY` in `backend/.env` and recreate the API container. A key saved in
Settings wins over it.

- KubeiQ checks the key on your server. It never contacts anyone, so this works without internet
  access.
- The key is stored encrypted and never shown again, only its last 4 characters. Adding, replacing
  and removing it is in **Settings › Activity**.
- To renew, select **Replace Key** and paste the new one.

### When a License Ends

| Time | What happens |
|------|--------------|
| Up to the last day | Everything is on |
| The next 14 days | Everything stays on. Admins see a notice on Overview and in **Settings › License** |
| After that | The Free limits apply to adding more |

Nothing is deleted when a license ends or is removed. Everyone can still sign in, every cluster and
project stays, and you can edit what you have. Only adding a user, project or cluster beyond the
Free limits is refused until there is a new key.

## What Can Go Wrong

| Message | Cause and fix |
|---------|---------------|
| `The Free plan allows up to 3 users` | Remove a user or revoke an invitation, or join the waitlist |
| `The Free plan allows 1 project` | Put the clusters and members in the existing project |
| `The Pro license ended on ...` when adding something | Add a new key under **Settings › License** |
| `This license key was changed or is incomplete` | Part of the key is missing or altered. Copy it again from the original message |
| `This license key was signed with a key this version of KubeiQ does not know` | Usually a newer key than this version. Upgrade KubeiQ, then add it again |
| `This server's clock says ...` | License dates use the server's clock. If the date is wrong, set the clock; nothing else is needed |
| `Too many attempts. Try again in a few minutes.` | Five failed sign-ins for that user name. Wait, then sign in again |
| `Your projects do not allow you to view ... here` | The user's projects do not cover that cluster or namespace. Add it to a project they are in |
| `Only admins can do this` | The action needs an admin |
| A new user sees no clusters | They are in no project, or the project has no clusters |
