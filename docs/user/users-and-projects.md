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

Nobody can sign in unless an admin allowed them, or listed one of their groups for
[company sign-in](company-sign-in.md).

1. Open **Settings › Users**.
2. Under **Allow Someone**, enter the **Email**, pick a **Role** and, for editors and viewers,
   the **Project**. Select **Allow**.
3. KubeiQ creates a password and shows it once. Share it; the person can change it under
   **Settings › Account** (at least 8 characters). With [Sign In with Google](google-sign-in.md)
   or your company's [OpenID Connect provider](company-sign-in.md) turned on there is no
   password: they sign in there with this email. With both on, choose one under **Signs In With**.

A user shows as **Invited** until the first sign-in, then with the time of the last one.

| Action on a user | Effect |
|------------------|--------|
| **Make Admin** / **Make User** | Changes between full access and project access |
| **Reset Password** (or **New Password** for an invited user) | Signs them out, revokes their API tokens and shows a new password once. Two-factor sign-in stays on |
| **Reset Two-Factor** | For a lost phone: signs them out and turns their two-factor sign-in off. See below |
| **Copy Sign-In Link** | For Google users: the address to sign in at |
| **Revoke Invitation** | For someone who has not signed in yet |
| **Give a Password** | For [company accounts](company-sign-in.md): turns them into a KubeiQ account with the access they have now |
| **Remove** | They lose access right away and are signed out |

### Roles

There are two account types, and two roles inside a project:

| Role | Sees | Changes |
|------|------|---------|
| **Admin** | Every cluster that is in a project, and all of Settings | Everything, including users, projects and clusters |
| **Editor** (in a project) | The project's clusters and namespaces | Cluster changes in that scope, when an admin has turned them on |
| **Viewer** (in a project) | The project's clusters and namespaces | Nothing in the cluster. Can run investigations |

A user who is not an admin sees only **Appearance**, **Account** and **API Tokens** in Settings.

### Custom Roles

With a [license](#license-key) that includes them, admins can make roles between Viewer and Editor:
someone who may restart workloads but not open a terminal, or look at workloads but not read logs.

1. Open **Settings › Projects** and, under **Custom Roles**, select **Add Role**.
2. Enter a **Name** and choose what the role allows. Some permissions come with others, which are
   then ticked and cannot be taken out: **Open a terminal** comes with **Browse files**, because a
   terminal can print any file.
3. Select **Add Role**, then edit a project and give the role to its members. New users can get it
   under **Settings › Users**, and [company groups](company-sign-in.md) under **Settings › Sign-In**.

| Group | Permissions |
|-------|-------------|
| Look | View, Read logs, Investigate |
| Workloads | Restart, Scale, Run jobs, Apply fixes, Edit YAML, Delete |
| Containers | Browse files, Open a terminal |
| Nodes | Cordon, Drain. These need a project with **All namespaces** |
| Team | Write notes |

- **Edit YAML** is broad: whoever can create objects can start containers of any kind.
- No role manages users, projects, roles or settings. That stays with admins.
- Everything that changes a cluster still needs [cluster changes](cluster-changes.md) to be on.
- Someone with several roles, by hand or through groups, has all of them, each only in the clusters
  and namespaces of its project.
- A changed role counts right away, also for people who are signed in. A terminal that is already
  open stays open until it is closed.
- A role that somebody has cannot be deleted. The message says which projects use it.
- [API tokens](mcp.md) only read, whatever the role of their owner.

When the license ends, everyone keeps the role they have. Custom roles can no longer be made, changed
or given to more people. You can still move people to Viewer or Editor and delete unused roles.

### Sessions and Sign-In Limits

- A browser session lasts 7 days (`KUBEIQ_SESSION_DAYS`). The session cookie is HttpOnly, and
  marked Secure when KubeiQ is served over HTTPS.
- After 5 failed sign-ins for one user name within 5 minutes, further attempts are refused for
  a few minutes.
- Passwords are stored as scrypt hashes.
- Sign-ins, failed ones included, are in **Settings › Activity**.

## Two-Factor Sign-In

Anyone who signs in with a password can add a second step: a code from an authenticator app on
their phone. A stolen password is then not enough to get in.

### Turn It On

1. Open **Settings › Account** and, under **Two-Factor Sign-In**, select **Turn On**.
2. Enter your password.
3. Scan the QR code with an authenticator app such as Google Authenticator, 1Password or Authy.
   Without a camera, add an account by hand with the key next to it.
4. Type the 6 digits the app shows and select **Turn On**. Your other browsers are signed out.
5. Save the 10 backup codes somewhere other than your phone. They are shown once.

From then on KubeiQ asks for a code after your password. Each code works once.

### Without Your Phone

Select **Use a backup code** when KubeiQ asks for the code. Each backup code works once;
**Settings › Account** shows how many are left, and **New Backup Codes** replaces them all.

With no phone and no backup codes, ask an admin to select **Reset Two-Factor** on your row under
**Settings › Users**. You are signed out, sign in with your password alone and can set it up again.
If the phone was stolen, have the password reset too.

An admin who is locked out signs in as `admin` with the master key, which never asks for a code,
and resets their own account from there.

### Require It

Under **Settings › Sign-In**, admins can turn on **Require two-factor for everyone with a
password**. At their next sign-in, people who do not have it yet set it up before they can do
anything else. People who are signed in already stay signed in until their session ends, at most 7
days later. While it is required, nobody can turn it off.

### Who Is Not Asked

| Who | Why |
|-----|-----|
| People who sign in with Google | Google has its own 2-Step Verification. Turn it on in the Google account |
| People who sign in with OpenID Connect or SAML | Their identity provider has its own second step. With LDAP, KubeiQ asks for the code |
| `admin` with the master key | It is the way back in when everyone else is locked out |
| [Personal API tokens](mcp.md) | Scripts cannot type a code. Tokens only read, and can be revoked |

A user who has a password with two-factor on is asked for the code after Google too.

Changing or resetting a password does not turn two-factor off.

## Projects

A project holds clusters and the people who may use them. KubeiQ shows only clusters that are in
a project.

1. Open **Settings › Projects** and select **Add Project** (the welcome setup creates the first
   one).
2. Enter a **Name** and, if you like, a **Description**.
3. Under **Clusters and namespaces**, choose a cluster. Leave the namespaces empty for **All
   namespaces**, or type the ones the project covers, for example `shop, payments`. Use
   **Add Cluster** for more.
4. Under **Members**, set each user to **No access**, **Viewer**, **Editor** or one of your
   [custom roles](#custom-roles).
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
| Users | No limit |
| Projects | 1 |
| Clusters | 5, counted as distinct clusters across projects |

**Settings › License** shows the plan and a meter for each limit.

When a limit is reached:

- Adding a project is refused with the limit and a link to the plans.
- A cluster beyond the limit still connects but stays outside the project until a place is free.
  Removing or hiding a cluster frees its place.

Every product, Watch, alerts, the assistant and the activity log are in every plan, and AI is never
metered: KubeiQ uses your own model and key.

| Plan | Price | Adds |
|------|-------|------|
| Pro | $30 a month for one install, not per user or node | Unlimited projects, 25 clusters, [custom roles](#custom-roles), [SAML and LDAP sign-in and roles by group](company-sign-in.md), support by email |
| Enterprise | Contact sales | Unlimited clusters, [activity export, retention and a live stream](activity-log.md), a contract and invoice |

The full list is in [Plans](../plans.md). Where a paid feature would be, KubeiQ says once which
plan has it and links to the prices, <https://kubeiq.wagdy.tech/pricing>. It shows no reminders.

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
project stays, and you can edit what you have. Only adding a project or cluster beyond the
Free limits is refused until there is a new key.

## What Can Go Wrong

| Message | Cause and fix |
|---------|---------------|
| `The Free plan allows 1 project` | Put the clusters and members in the existing project |
| `The Pro license ended on ...` when adding something | Add a new key under **Settings › License** |
| `This license key was changed or is incomplete` | Part of the key is missing or altered. Copy it again from the original message |
| `This license key was signed with a key this version of KubeiQ does not know` | Usually a newer key than this version. Upgrade KubeiQ, then add it again |
| `This server's clock says ...` | License dates use the server's clock. If the date is wrong, set the clock; nothing else is needed |
| `Too many attempts. Try again in a few minutes.` | Five failed sign-ins for that user name. Wait, then sign in again |
| `This code does not work. Each code works once, so wait for the next one` | A wrong or already used code. If every code fails, let your phone set its time automatically, and check the server's clock: more than 30 seconds apart is too much |
| `Too many wrong codes. Try again in 5 minutes` | Five wrong codes in a row. Each further one doubles the wait, up to an hour. A new sign-in does not shorten it |
| `Your projects do not allow you to ... here` | The user's projects do not cover that cluster or namespace, or their role there does not allow it. Add it to a project they are in, or give them another role |
| `Only admins can do this` | The action needs an admin |
| A new user sees no clusters | They are in no project, or the project has no clusters |
