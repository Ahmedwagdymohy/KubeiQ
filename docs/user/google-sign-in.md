# Sign In with Google

People you allow can sign in with their Google account instead of a password. It is part of the
free core and is invite only: KubeiQ never creates an account at sign-in. Each install uses its
own Google OAuth client; KubeiQ ships no shared one.

Generic OIDC, LDAP and SAML are planned Enterprise features and are not part of this.

## Before You Start

Google accepts redirect URIs on a domain or on `localhost`, not on an IP address. A server that
people reach by IP needs a domain first. See "HTTPS with a Domain" in [Install](install.md).

## Set It Up

1. Sign in to KubeiQ as an admin **at the address your team will use**, and open
   **Settings › Sign-In**. The **Redirect URI** shown there is computed from the address in your
   browser, so it is only right when you open the page at the final address.
2. In the Google Cloud console, under **APIs & Services › Credentials**, create an OAuth client
   of type **Web application** and add the redirect URI from step 1 as an authorized redirect
   URI. It ends in `/api/v1/auth/google/callback`.
3. Back in KubeiQ, paste the **Client ID** and the **Client Secret**.
4. Turn **Sign in with Google** on and select **Save**.

The client secret is encrypted when saved and never shown again; the form shows its last four
characters. The sign-in page now offers Google next to the user name and password form.

Passwords and the master key keep working.

KubeiQ does not ask Google users for a second step: turn on 2-Step Verification in Google. Someone
who also has a KubeiQ password with
[two-factor sign-in](users-and-projects.md#two-factor-sign-in) on is asked for that code as well.

## Allow People

Only people you allow can sign in, and only with the Google account of exactly that email.

1. Open **Settings › Users**.
2. Under **Allow Someone**, enter the **Email**, pick a **Role** and, for editors and viewers,
   the **Project**:

   | Role | What they can do |
   |------|------------------|
   | **Viewer** | Sees the clusters of the project and investigates |
   | **Editor** | Like a viewer, and makes changes in the project when cluster changes are on |
   | **Admin** | Full access, including Settings and users |

3. Select **Allow**.

With Google sign-in on, the person gets no password. They show as **Invited** until their first
sign-in. Use **Copy Sign-In Link** on their row to send them the address.

With Google sign-in off, KubeiQ creates a password instead and shows it once, for you to share.

Each allowed person counts toward the plan's user limit. See
[Users and Projects](users-and-projects.md).

## How It Works

The flow runs on the KubeiQ server (OpenID Connect with PKCE). The browser goes to Google and
returns to the callback, which exchanges the code for an ID token and verifies its signature,
audience, issuer, expiry and nonce, and that Google marks the email as verified. KubeiQ asks for
the `openid`, `email` and `profile` scopes only. A sign-in must finish within 10 minutes of
starting.

## What Can Go Wrong

| Symptom | Cause and fix |
|---------|---------------|
| Google shows a redirect URI mismatch | The URI registered in Google Cloud differs from the one in **Settings › Sign-In**. Open Settings at the address people use and copy it again |
| Google refuses the redirect URI | It is an IP address. Use a domain or `localhost` |
| Someone is refused after choosing their Google account | Their email is not under **Settings › Users**, or they picked another Google account |
| The sign-in page has no Google option | The switch is off, or the client ID or secret is missing |
| Sign-in fails after a long pause on Google's page | The sign-in expired. Start again |
