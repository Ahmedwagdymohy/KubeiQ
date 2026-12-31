# 0031 — Company sign-in with OpenID Connect, SAML and LDAP

- **Status:** Accepted. Amended by ADR 0039: OpenID Connect moved to core (by invitation), the feature is Pro, not Enterprise
- **Date:** 2026-12-25
- **Extends:** ADR 0008 (users), 0013 (Google sign-in), 0020 (licenses), 0022 (two-factor)

## Context
Larger teams manage people in one place: Entra ID, Okta, Keycloak, Active Directory. They want KubeiQ
to use those accounts, to give access by group, and to lose access with the group. This is the
Enterprise feature `sso`, so it lives in `ee/`. It is also a new way past the front door, so each
part below says what it refuses.

## Decision

### What is in core and what is in `ee/`
1. **`Extensions` gets two fields.** `public_routers`, for routes a browser needs before there is a
   session, and `sign_in`, which says what the login page offers and checks a password that lives in
   a directory. Core knows nothing about OIDC, SAML or LDAP.
2. **The tables are in core** (migration 0028). There is one Alembic history, and a second one for
   `ee/` would have to be ordered against it on every upgrade. The tables are about accounts in
   general, and core needs them without `ee/`: deleting a user, resetting the workspace and turning
   an account back into a normal one must work on an install whose license or `ee/` folder is gone.
   - `external_identities`: provider and lasting id of a user, one per user
   - `group_memberships`: projects given by groups, next to `project_members`
   - `users.group_role`, `users.access_until`
   - `sign_in_tickets`: SAML answers that were used or wait for the browser
3. **Shared with Google sign-in**: the sealed flow cookie with state, nonce and PKCE
   (`auth/oauth.py`), and what follows a sign-in (`api/signin.py`). Google now uses the same code.

### Whose account it is
4. **The provider's lasting id decides**: `sub`, the SAML persistent NameID (or a chosen attribute),
   `objectGUID` or `entryUUID`. Together with the provider it names one user. Email and name are only
   a label. SAML NameIDs that are emails or transient are refused as an id.
5. **An existing user is never linked by email.** When the name is taken, the sign-in is refused and
   says what to do: sign in the old way and connect the account under Settings › Account. That
   needs the KubeiQ password and the two-factor code, then a sign-in at the provider in the same
   browser. The password is removed afterwards, so someone who leaves has no second way in. An account
   without a password here (Google) needs a sign-in from the last 10 minutes instead.
6. **Google sign-in, which goes by email, never opens a company account.** The master key admin
   cannot be connected or taken.
7. **New accounts** are made at the first sign-in, only for people in a listed group and only within
   the plan's user limit.

### What they may do
8. **Groups give roles by rules**: a group gives admin, or viewer or editor of one project. Someone in
   several gets all of it.
9. **What groups give is stored apart from what an admin set by hand**, and the higher one counts. So
   each sign-in can replace the group part without losing the other, and Settings can show which is
   which. An admin through a group cannot be made a user in KubeiQ: the next sign-in would undo it.
10. **In no listed group: no access.** The sign-in is refused, sessions end and API tokens stop, also
    for access that was set by hand. That stays on record and counts again if they come back.
11. **Access runs out.** Providers do not tell KubeiQ that someone left, so each sign-in is good for
    24 hours (1 to 720, or the provider's shorter session). After that sessions, personal API
    tokens and public report links wait for the next sign-in. SCIM or back-channel logout would be faster and can come later.
12. **An error is never "removed".** A directory that is slow or down ends nobody's access.

### When the license ends
13. People with an account keep signing in, with at most the access they had: roles may go down, never
    up. No new accounts, no connecting, and the settings can only be turned off. Nobody is locked out
    and nobody gains.
14. **Give a Password** under Users turns a company account into a normal one with the access it has
    now. It is core code, so it works with no license, no provider and no `ee/`.

### Two-factor
15. OpenID Connect and SAML are like Google: the provider has its own second step, and KubeiQ neither
    asks nor requires one. LDAP users type a password into KubeiQ and nothing else is checked, so
    KubeiQ's two-factor is offered to them and the "require" rule covers them.

### OpenID Connect
16. Authorization code with PKCE, state and nonce. Discovery must name the saved issuer. ID tokens
    are checked with PyJWT against the provider's published keys only: asymmetric algorithms from a
    fixed list (never `none` or HMAC), a key that fits by id, type and use, then issuer, audience,
    `azp`, expiry and nonce. Keys inside a token are ignored.

### SAML
17. Only sign-ins that start at KubeiQ. The assertion itself must be signed. Audience, recipient,
    `InResponseTo`, times and issuer are checked against KubeiQ's saved address, not the request's
    Host header. Not supported: encrypted assertions, signed requests, single logout.
18. **Wrapping**: only the element the library returns as signed is read. Before that, a document with
    a document type, an entity, a comment, two assertions or a repeated ID is refused.
19. **Replay and other browsers**: the provider's page posts from another site, so our cookie does not
    come along. The checked answer waits in `sign_in_tickets` under its request's hash, and the
    next step, which does carry the cookie, takes it. One answer per request, ever.
20. **`signxml`** checks signatures (Apache-2.0, maintained). It brings `lxml` (BSD, wheels for amd64
    and arm64) and a small timestamp client, and needs nothing from apt, so `python:3.12-slim` stays
    as it is. Not chosen: python3-saml (needs the xmlsec library, last release 2023), pysaml2 (runs
    the `xmlsec1` program), minisaml (does not check the recipient).

### LDAP
21. LDAPS or StartTLS, always with the certificate and name checked before a password is sent. There is
    no switch to turn that off; a private authority's certificate can be pasted. No unencrypted mode.
22. A service account finds the person, then KubeiQ signs in to the directory as them. Names are
    escaped, empty passwords and NUL never reach the directory, two matches are refused, referrals
    are not followed, everything has a timeout.
23. The directory is asked about each listed group, with Active Directory's in-chain rule for groups in
    groups. Other directories count direct members (`member`, `uniqueMember`).
24. Its own form on the login page, so a KubeiQ password or the master key is never sent to the
    directory. Attempts are counted with core's, by name and by person.
25. **`ldap3`** (LGPL-3.0, used unchanged, pure Python). Its last release is from 2021, which is its
    weak point; the protocol is stable and TLS checks are done by Python instead. Not chosen:
    python-ldap (a compiler and OpenLDAP in the image), bonsai (no arm64 wheel for Linux).

### Settings
26. One provider of each kind. Secrets are encrypted and write-only, and must be typed again when the
    address they go to changes. Server-side requests refuse metadata addresses, allow private ones and
    follow no redirects, like AI endpoints. Changes are audited with the rules but without secrets.
27. The libraries are in a dependency group, `ee`, which is on by default. `uv sync --no-group ee`
    leaves them out, for a core without the `ee/` folder. With the folder but without the packages,
    KubeiQ says what is missing and does not start.

## Consequences
- Someone removed from a group can keep access for up to the recheck time. An admin can remove them
  at once.
- Changing the provider, or the LDAP search base, makes everyone a new person. They are refused while
  their name is taken: an admin gives them a password and they connect again.
- Active Directory's primary group (usually Domain Users) is not a listed member and cannot be used.
- Entra ID leaves groups out of the token above 200. The sign-in then fails with that reason; assign
  only the needed groups to the application.
- The name of a sign-in server is resolved for the check and again for the call, so an attacker who
  controls its DNS could answer differently. Only admins can set that address.
