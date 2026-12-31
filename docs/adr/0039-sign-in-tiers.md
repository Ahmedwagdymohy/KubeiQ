# 0039 — One OpenID Connect provider is free; SAML, LDAP and groups are Pro

- **Status:** Accepted
- **Date:** 2026-12-31
- **Amends:** ADR 0013 ("generic OIDC stays Enterprise") and ADR 0031 (what is in core and in `ee/`,
  whose account it is, when the license ends). Everything else in both stands
- **Builds on:** ADR 0020 (licenses), ADR 0080 (plans)

## Context
Company sign-in (OpenID Connect, SAML, LDAP) was one Enterprise feature in `ee/`. Basic single
sign-on is the most resented gate in open-core tools, and AutoKube, KubeGlass and Headlamp give
OpenID Connect away. The founder decided: one generic OIDC provider is free core, SAML and LDAP move
from Enterprise to Pro.

Free OIDC needs an answer to "who may sign in" that is not groups, because mapping groups to roles
stays paid: it is what an organisation needs once people are managed in one place.

## Decision

### What is where
1. **OpenID Connect is core** (Apache-2.0): `auth/oidc/` (the settings document, the protocol, calls
   to an address an admin typed, who a person is) and `api/v1/oidc.py` (sign-in and
   `/settings/oidc`). The code moved from `ee/` unchanged in what it checks (ADR 0031, point 16); the
   copyright holder is the same, so the move is a relicensing by its owner. PyJWT becomes a core
   dependency.
2. **`ee/` keeps** SAML, LDAP, groups to roles for all three kinds, connecting an existing account by
   its owner, and `/settings/sso`. It imports from core; core never imports it.
3. **The license feature `sso` now means "SAML, LDAP and groups"** and is in Pro (ADR 0080). There
   is still one provider of each kind, so "one OIDC provider" needs no limit of its own.
4. **The extension point grows by one question** (`auth/providers.py`): `company_user(provider,
   person, link_to)`. Core asks it first for every person a provider vouched for. `ee/` answers when
   the provider has groups or an account is being connected, and says "not mine" for an OIDC provider
   without groups. The sign-in routes of all kinds end in one core function (`oidc.enter`), and the
   redirect URI did not change, so no provider has to be set up again.
5. **Core stores groups and never reads them.** `rules` is a field of the settings document, like
   the group tables are core tables (ADR 0031, point 2). `/settings/oidc` keeps saved groups as they
   are and can only remove them.

### Who may sign in, without groups
6. **By invitation.** An admin allows an email under Users with a role, as for Google (ADR 0013).
   That makes an account with no password and no identity: an invitation. No account is ever made at
   sign-in.
7. **The first sign-in is matched by email, every later one by the provider's lasting id.** The
   invitation goes to the person the provider names with that address: the `email` claim unless
   `email_verified` is false, or a `preferred_username` that is an address (Entra ID sends no
   `email_verified`). The identity (`issuer` + `sub`) is stored then, and from that moment the
   email is a label again.
8. **This narrows ADR 0031, point 5, and does not break it.** "An existing user is never linked by
   email" protected accounts that have another way in. That holds: an account with a password, a
   Google account, or one that already belongs to a person at a provider is never opened by a
   matching email. Only an invitation, which an admin made for exactly this, can be taken, and once.
9. **An admin can turn an account into an invitation** ("Use Company Sign-In"): the password and
   KubeiQ's two-factor go, sessions and API tokens end, roles stay. Its user name must be an email.
   Admins can already remove and re-allow anyone, so this gives them nothing new. With groups, the
   owner connects the account instead (ADR 0031, point 5), because there the admin does not choose
   who people are.
10. **Access runs out as before** (ADR 0031, point 11): each sign-in counts for 24 hours by default.
    Core does not learn that someone left; an admin removes them, or the time passes.
11. **With both Google and OIDC on**, an invitation is for one of them, Google by default as
    before. Google sign-in still never opens a company account (ADR 0031, point 6).

### When there are groups and no license
12. Unchanged from ADR 0031, point 13: people keep signing in with at most what they had. New: the
    admin may remove the groups, which turns the provider into the free kind. Everyone who has an
    account keeps it with the access they hold; their groups no longer change it.

## Consequences
- **The provider is trusted to say whose email is whose**, for the first sign-in only. A provider
  that lets people set an unverified address for themselves could let one employee take another's
  pending invitation. The Users page shows invitations as Invited until taken, the first sign-in is
  in the activity log with who took it, and the docs say to check before allowing an admin.
- A team on Free that used Google sign-in can add OIDC next to it; nothing migrates by itself.
- A Pro license key signed before this decision turns `sso` on with the next update (ADR 0080).
- Enterprise keeps no sign-in feature of its own today. SCIM and required company sign-in are the
  planned ones.
- `ee/` lost about 350 lines to core. Its tests for groups still run against the moved code.
- Not tried against a real provider: the tests use a provider that runs inside the test.
