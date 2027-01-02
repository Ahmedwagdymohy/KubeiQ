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
7. **The first sign-in is matched by a verified email, every later one by the provider's lasting
   id.** The invitation goes to the person for whom the provider sends `email` with
   `email_verified` true (or the text "true"). Nothing else counts by default: not a missing
   `email_verified`, not any other value, not `preferred_username`. The identity (`issuer` +
   `sub`) is stored then, and from that moment the email is a label again.

   Two settings widen this, each off by default, each an admin's explicit choice with a warning
   in the form and in the activity log, because both rest on what people cannot change about
   themselves at that provider:
   - `email_from_username`: `preferred_username` counts when it is an address. Entra ID needs
     this one: it sends no `email_verified`, and its optional `email` claim can be user-edited,
     while the sign-in name is managed by directory admins (for a single-tenant application).
   - `email_unstated`: an `email` with no `email_verified` at all counts. An explicit false
     never does.

   (A security review of the first version found that it accepted both by default, so a
   colleague who could set their sign-in name could take an invitation.)
7a. **Addresses are plain ASCII, in one form.** Invitations for OpenID Connect are saved, and
   claims matched, only as `auth/oidc/person.address` returns them: ASCII letters, digits and
   `. _ % + ' -`, lower case. Anything else is refused when inviting and ignored in a token.
   Lower-casing other alphabets can turn one address into another (U+212A becomes "k").
7b. **An invitation to be an admin is confirmed by an admin.** The first sign-in to an account
   whose role is admin at that moment stores the identity as *pending* and signs nobody in. Under
   Users an admin sees what the provider calls that person and confirms ("It Was Them") or
   refuses ("Not Them", which removes the identity and reopens the invitation). A pending
   identity is nobody for every rule, groups included. This covers "Use Company Sign-In" on an
   admin and a viewer invitation raised to admin before its first sign-in.
   Considered instead: a one-time code the inviting admin hands over, typed at first sign-in.
   Stronger as proof, but another secret to pass around and a new screen; confirmation reuses
   the Users page and needs nothing from the invitee. The label shown is the provider's and can
   be chosen by the person, so the page tells the admin to ask them. Editors and viewers do not
   wait: for them the verified email is the whole check.
7c. **What the admin is shown, and what is remembered.** Next to the provider's words: the
   subject id (compare it in the provider's console; nobody chooses it), how the address came to
   count (`matched_by`: verified, or which of the two settings let it in) and the time. The same
   is shown before an account of the provider is made an admin by hand, and written to the
   activity log with it. There is no second waiting state for that: the admin acts with the
   facts in front of them. A refused person (`refused_identities`: user, issuer, subject) is
   answered "not invited" for that invitation from then on, so they cannot take it back before
   the right person signs in; the rows go when the invitation is confirmed, removed, or replaced
   by a password.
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
    account keeps it with the access they hold; their groups no longer change it. **That access
    becomes hand-set at that moment** (`group_role` and group memberships turn into `role` and
    project members), with or without a license, so an admin can change it afterwards. Otherwise
    an admin by group would stay one whom nobody can demote.
13. **Groups that nothing reads give nothing.** When no extension is loaded at all (`ee/` removed)
    and groups are still saved, group access cannot be kept up to date. It ends at the person's
    next sign-in, removing the groups ends it for everyone, and an admin may demote an admin by
    group in the meantime. What was set by hand stays.

### Routes anyone can open
14. `/auth/sso/oidc/callback` takes 60 answers a minute from one client address that fail or
    reach the provider (`KUBEIQ_SSO_ANSWERS_PER_MINUTE`, 0 for none); beyond that it answers at
    once, without a lookup, an activity record or a call to the provider. `/start` is not
    counted: it writes nothing and asks the provider nothing that is not remembered (endpoints
    for ten minutes, a failure for 30 seconds), and counting it would let one visitor lock
    everyone out where a proxy hides addresses. The counter is per process and per address as
    the proxy reports it, so a second proxy in front must be named in `trusted_proxies`
    (`deploy/Caddyfile`, user docs). The image keeps `--forwarded-allow-ips "*"`: the API port is
    reachable only from KubeiQ's proxy, whose address is not fixed.

## Consequences
- **The provider is trusted to say whose email is whose**, for the first sign-in only: by default
  only for addresses it says it verified. With one of the two settings on, a provider that lets
  people set that value for themselves lets one employee take another's invitation as editor or
  viewer; an admin's waits for confirmation. An account taken as a viewer and made admin later is
  not checked again.
- Entra ID does not work until an admin turns on "Use the sign-in name as the email".
- New columns `external_identities.pending` and `matched_by`, new table `refused_identities`
  (migrations `plans_0001`, `plans_0002`, additive).
- A team on Free that used Google sign-in can add OIDC next to it; nothing migrates by itself.
- A Pro license key signed before this decision turns `sso` on with the next update (ADR 0080).
- Enterprise keeps no sign-in feature of its own today. SCIM and required company sign-in are the
  planned ones.
- `ee/` lost about 350 lines to core. Its tests for groups still run against the moved code.
- Not tried against a real provider: the tests use a provider that runs inside the test.
