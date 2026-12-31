# Company Sign-In

People sign in to KubeiQ with the account they already have at work.

| Plan | What you get |
|------|--------------|
| Every plan, Free included | One **OpenID Connect** provider (Entra ID, Okta, Keycloak, Auth0 and others). You allow people by email under **Users** |
| Pro and Enterprise | Also **SAML** and **LDAP** (Active Directory included), and **groups** at your provider that decide who signs in and with which role |

See [Plans](../plans.md). [Sign In with Google](google-sign-in.md) and passwords are in every plan
too.

## Before You Start

- Open KubeiQ at the address your team will use, with HTTPS. The values shown for your provider are
  built from it.
- Keep the master key. The `admin` user always signs in with it, whatever happens to the provider.

Set everything up as an admin under **Settings › Sign-In**, **Company Sign-In**. Fill in the form,
select **Test Connection**, turn the switch on and select **Save**. Then try a real sign-in in a
private window before you tell your team: only that checks the secret.

## OpenID Connect

1. At your provider, create a **web application** and add the **Redirect URI** KubeiQ shows.
2. Enter the **Issuer**, **Client ID** and **Client Secret**.
3. Allow people, in one of two ways.

### Allow People by Email (Every Plan)

1. Open **Settings › Users** and, under **Allow Someone**, enter the person's email and a role.
   They get no password and show as **Invited**.
2. They open KubeiQ and choose **Continue with** your provider's name.

How KubeiQ knows who is who:

- **The first sign-in is matched by email.** The account goes to the person for whom your
  provider says it **verified** that address (`email` with `email_verified: true`). An address
  the provider does not call verified, and the sign-in name, are not used unless you choose so
  below.
- **An invitation to be an admin waits for you.** After their first sign-in the person cannot get
  in yet. Under **Users** the row shows what the provider calls them, their **ID at the
  provider** (the provider's own, nobody can choose it; compare it with the user's ID in your
  provider's admin console), how their email came to count, and **It Was Them** and **Not
  Them**. Ask the person before you confirm: a display name can be chosen, and whoever you
  confirm becomes an admin. **Not Them** opens the invitation again, and that person at the
  provider cannot take it a second time. The same happens when you move an admin with **Use
  Company Sign-In**.
- **Editors and viewers do not wait.** When you later select **Make Admin** for someone who
  signs in with your provider, KubeiQ shows the same details first, and the activity log keeps
  them. Check them: whoever took the invitation is who becomes the admin.
- **Only plain addresses.** Letters a to z, digits and `. _ % + ' -`. Other alphabets have
  characters that look the same, so such an address is never allowed and never matched.
- **After that the email means nothing.** KubeiQ remembers your provider's own lasting ID for the
  person, so a changed or reused address opens no account.
- **Only an invitation can be taken this way.** An account with a password, a Google account, or
  one somebody already signed in to is never opened because an email matches.
- Nobody else gets in, and no account is made at sign-in.

Your provider is trusted to say whose address is whose.

#### Providers That Do Not Say "Verified"

Under **More Options**, **Whose Invitation Is Whose**. Both are off at first. Turn one on only when
people cannot change that value for themselves at your provider: whoever can set it to an allowed
email takes that invitation (an admin's still waits for you).

| Switch | For | Check first |
|--------|-----|-------------|
| **Use the sign-in name as the email** | Microsoft Entra ID. It sends the sign-in name (`preferred_username`) and no `email_verified` | Only your directory admins can change sign-in names, and the application is for accounts of your organization only, not personal Microsoft accounts or other tenants |
| **Accept an email the provider does not call verified** | Providers that send `email` and leave `email_verified` out | People cannot edit their own email there, or the provider checks it |

An email the provider calls unverified (`email_verified: false`) is never used. For Entra ID use
the first switch, not the second: its `email` claim can be edited by users in some setups.

To move someone who already has a KubeiQ password, select **Use Company Sign-In** on their row
under **Users**. Their user name must be their email. The password stops working, they are signed
out, and they keep their roles. **Give a Password** is the way back.

People sign in again after 24 hours (**Sign in Again After** under **More Options**). KubeiQ is
not told when someone leaves your company, so remove them under **Users**, or wait for that time
to pass: without a sign-in at your provider they do not get back in.

### Let Groups Decide (Pro and Enterprise)

Create groups at your provider, for example `kubeiq-admins` and `kubeiq-viewers`, and list them
under **Groups** in the form. **Only people in a group you list can sign in**, they get an account
at their first sign-in, and nobody has to allow them. Make the provider put the person's groups
into the **ID token**. KubeiQ reads the claim `groups`; change it under **More Options** when yours
has another name.

With no group listed, people are allowed by email as above.

| Provider | Issuer | Groups |
|----------|--------|--------|
| Entra ID | `https://login.microsoftonline.com/<tenant-id>/v2.0` | Add the groups claim under Token configuration. It holds group **IDs**, so enter those. Choose "groups assigned to the application", because above 200 groups Entra sends none |
| Okta | `https://<your-domain>.okta.com` | Add a groups claim to the ID token, and `groups` to **Scopes** when your setup needs it |
| Keycloak | `https://<host>/realms/<realm>` | Add a Group Membership mapper named `groups` to the client. With "Full group path" on, names start with `/` |

## SAML

SAML needs Pro or Enterprise.

1. At your provider, create a SAML application with the **Entity ID** and **Reply URL** KubeiQ shows.
2. Let it sign the **assertion** (not only the response) with SHA-256, and do not encrypt it.
3. Set the name ID to **persistent**. KubeiQ refuses an email as the ID, because an address can pass to
   someone else. If your provider has no persistent name ID, enter an attribute that never changes as
   the **ID Attribute** under **More Options**.
4. Send the groups in an attribute called `groups` and the email in `email`, or enter your names under
   **More Options**.
5. Enter the provider's entity ID, sign-on URL and signing certificate.

In Entra ID the usual names are long: groups are
`http://schemas.microsoft.com/ws/2008/06/identity/claims/groups`, the email is
`http://schemas.xmlsoap.org/ws/2005/05/identity/claims/emailaddress`, and
`http://schemas.microsoft.com/identity/claims/objectidentifier` is a good **ID Attribute**.

Before your provider changes its certificate, paste the new one below the old one. Sign-ins start at
the KubeiQ sign-in page; opening KubeiQ from a tile at your provider is not supported.

## LDAP and Active Directory

LDAP needs Pro or Enterprise.

1. Create a service account that can read people and groups, and nothing more.
2. Enter the server, the service account's full name (DN), its password and the search base.
3. Leave **Username Attribute** at `sAMAccountName` for Active Directory. Elsewhere it is often `uid`.
4. If the server's certificate comes from your own authority, paste that authority's certificate under
   **More Options**. The connection is always encrypted and the certificate always checked.
5. Enter a name under **Look Up Someone** and select **Test Connection**. It shows that person's groups,
   which you can add from there, and what they would get.

Groups are full names, such as `cn=kubeiq-admins,ou=groups,dc=example,dc=com`. In Active Directory
groups inside groups count. In other directories only direct members do. "Domain Users" cannot be
used.

On the sign-in page people choose **Continue with Company Directory** and type their directory
password.

## Groups

Groups need Pro or Enterprise.

| Role | What the group gets |
|------|---------------------|
| **Viewer**, **Editor** or a [custom role](users-and-projects.md#custom-roles) | That role in the project you choose |
| **Admin** | Full access, Settings included |

- Someone in several groups gets all of it, and the higher role in the same project.
- Access is worked out again at every sign-in.
- What you set by hand under **Users** and **Projects** is kept. The higher role counts.
- Someone in none of the listed groups any more is signed out and their API tokens stop. What you set by
  hand counts again if they come back.
- KubeiQ learns about a change when the person signs in again: after 24 hours at most, or what you set as
  **Sign in Again After**. To shut someone out now, remove them under **Users** too.
- A new person gets an account at their first sign-in, if your plan has room.

## People Who Already Have a KubeiQ Account

This is for groups. Where you allow people by email, use **Use Company Sign-In** under **Users**
instead.

KubeiQ never opens an existing account because the email matches. That person sees "A KubeiQ user with
your name exists already". They:

1. Sign in the way they did before.
2. Open **Settings › Account** and, under **Company Account**, select **Connect**.
3. Enter their KubeiQ password (and two-factor code) and sign in at the provider. People who use Google
   have no KubeiQ password: they need to have signed in within the last 10 minutes.

They keep their projects and history. The old password stops working.

Do not add people under **Allow Someone** when they will use company sign-in: that takes their name.

## Two-Factor

With OpenID Connect and SAML, turn the second step on at your provider. KubeiQ does not ask for one. With
LDAP, KubeiQ's own [two-factor sign-in](users-and-projects.md#two-factor-sign-in) applies, and
**Require two-factor** covers those people.

## When the License Ends

OpenID Connect with people allowed by email is in every plan and goes on as before.

With SAML, LDAP or groups, people who have signed in before still can, with the access they have or
less. New people cannot, and those settings can only be turned off. For OpenID Connect you can also
select **Allow People by Email Instead**: the groups are removed, everyone keeps the account and
access they have, and new people need their email allowed. What a group gave someone is theirs
from then on as if you had set it by hand, so you can change it under **Users** and **Projects**,
also for someone who was an admin through a group.

If the commercial part of KubeiQ is not installed at all, groups that are still saved give
nothing: what they gave ends at the person's next sign-in, and an admin can change it before.

If the provider is gone too, open **Settings › Users** and select **Give a Password** on someone's row.
Their account becomes a normal KubeiQ account with the access it has now.

## Behind Another Proxy

KubeiQ counts answers to a company sign-in per visitor address, 60 a minute
(`KUBEIQ_SSO_ANSWERS_PER_MINUTE` in `backend/.env`, `0` for no limit). Opening the sign-in page is
not counted.

With a load balancer or an ingress in front of KubeiQ's own proxy, every visitor arrives with that
one address, so they share the 60, and one visitor who sends failing answers can keep everyone
from signing in for as long as they go on. Tell KubeiQ's proxy which addresses are yours: uncomment
the `trusted_proxies` block at the top of `deploy/Caddyfile` in the install folder, put your load
balancer's address range in it, and run `docker compose restart proxy`. Name only addresses you
run. Signing in with the master key or a password is not affected by this limit.

## What Can Go Wrong

The sign-in page says little on purpose. The reason is under **Settings › Activity**, as a failed
sign-in.

| Symptom | Cause and fix |
|---------|---------------|
| "This account is not allowed yet" | Their email is not under **Users**, it belongs to an account with a password (use **Use Company Sign-In**), the provider sends another address, or it does not say the address is verified (see **Providers That Do Not Say "Verified"**; Entra ID needs a switch there). Activity says which |
| "An admin has to confirm your first sign-in" | The invitation makes them an admin. Open **Users** and select **It Was Them** |
| "Too many sign-ins from here" | More than 60 sign-ins a minute came back from one address, failed ones included. Wait a minute. If it happens to everyone at once, see **Behind Another Proxy** |
| "You are in none of the groups" | The group is not listed, is written differently, or the provider sends no groups. Activity says which |
| "The sign-in took too long" | It was started in another browser or more than 10 minutes ago, or the address in the form is not the one people use |
| "This account could not be confirmed" | See Activity. Often the secret, the certificate, or a server clock that is off by more than a minute |
| "Your company's sign-in does not answer" | KubeiQ's server cannot reach the provider, or does not trust its certificate |
| Activity: the NameID is an email address | Use the persistent format or an **ID Attribute** |
| Activity: too many groups | Assign only the needed groups to the application in Entra ID |
| Everyone's name is taken after changing the provider | The IDs changed. Use **Give a Password**, then let people connect again |
