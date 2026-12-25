# Company Sign-In

People sign in to KubeiQ with the account they already have at work, and their groups there decide
what they can do. Three ways are supported: **OpenID Connect**, **SAML** and **LDAP** (Active
Directory included).

This needs a license with SSO. See [License Key](users-and-projects.md#license-key). Without one,
use [Sign In with Google](google-sign-in.md) or passwords.

## Before You Start

- Open KubeiQ at the address your team will use, with HTTPS. The values shown for your provider are
  built from it.
- Create groups at your provider, for example `kubeiq-admins` and `kubeiq-viewers`. **Only people in
  a group you list can sign in.**
- Keep the master key. The `admin` user always signs in with it, whatever happens to the provider.

Set everything up as an admin under **Settings › Sign-In**, **Company Sign-In**. Fill in the form,
select **Test Connection**, turn the switch on and select **Save**. Then try a real sign-in in a
private window before you tell your team: only that checks the secret and the groups.

## OpenID Connect

1. At your provider, create a **web application** and add the **Redirect URI** KubeiQ shows.
2. Enter the **Issuer**, **Client ID** and **Client Secret**.
3. Make the provider put the person's groups into the **ID token**. KubeiQ reads the claim `groups`;
   change it under **More Options** when yours has another name.

| Provider | Issuer | Groups |
|----------|--------|--------|
| Entra ID | `https://login.microsoftonline.com/<tenant-id>/v2.0` | Add the groups claim under Token configuration. It holds group **IDs**, so enter those. Choose "groups assigned to the application", because above 200 groups Entra sends none |
| Okta | `https://<your-domain>.okta.com` | Add a groups claim to the ID token, and `groups` to **Scopes** when your setup needs it |
| Keycloak | `https://<host>/realms/<realm>` | Add a Group Membership mapper named `groups` to the client. With "Full group path" on, names start with `/` |

## SAML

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

People who have signed in before still can, with the access they have or less. New people cannot, and the
settings can only be turned off.

If the provider is gone too, open **Settings › Users** and select **Give a Password** on someone's row.
Their account becomes a normal KubeiQ account with the access it has now.

## What Can Go Wrong

The sign-in page says little on purpose. The reason is under **Settings › Activity**, as a failed
sign-in.

| Symptom | Cause and fix |
|---------|---------------|
| "You are in none of the groups" | The group is not listed, is written differently, or the provider sends no groups. Activity says which |
| "The sign-in took too long" | It was started in another browser or more than 10 minutes ago, or the address in the form is not the one people use |
| "This account could not be confirmed" | See Activity. Often the secret, the certificate, or a server clock that is off by more than a minute |
| "Your company's sign-in does not answer" | KubeiQ's server cannot reach the provider, or does not trust its certificate |
| Activity: the NameID is an email address | Use the persistent format or an **ID Attribute** |
| Activity: too many groups | Assign only the needed groups to the application in Entra ID |
| Everyone's name is taken after changing the provider | The IDs changed. Use **Give a Password**, then let people connect again |
