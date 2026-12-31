# 0080 — One list says which plan has what

- **Status:** Accepted
- **Date:** 2026-12-31
- **Builds on:** ADR 0001 (open core), ADR 0020 (license keys), ADR 0038 (free plan)
- **Amends:** ADR 0020, the plan contents in its context and "the names are listed in
  `ee/tools/license_tool.py`"

## Context
What each plan includes was written in five places: the license tool (which features a key gets),
Settings › License (a sentence per plan), the user docs, the website and the heads of whoever wrote
each "not in your plan" message. They had already drifted, and the founder then changed the plans:
Pro is $30 a month per install, company sign-in with SAML and LDAP moves from Enterprise to Pro, and
one OpenID Connect provider is free (ADR 0039).

## Decision
1. **`backend/src/kubeiq/auth/plans.py` is the list.** It names the three plans (price as people read
   it, what the price is for, the limits a license gets by default) and every feature with the
   smallest plan that has it. A paid feature also names its flag, which is what
   `plan.has_feature(flag)` is asked. A larger plan has everything a smaller one has.
2. **It is in core, and it is a description.** Core gates nothing: a free feature has no flag and no
   check, and a paid feature lives in `ee/`. The list is Apache-2.0 because the free app has to say
   honestly which plan a feature belongs to.
3. **Everything else reads it.**
   - A license turns on the flags of **its plan as the list says today**, plus any flags the key
     itself carries. So a feature that moves into a smaller plan reaches every license of that plan
     with the next update and no new key, and the key's own list is only for a deal that adds
     something.
   - The license tool takes a key's flags and default limits from it.
   - Refusals name the plan: `plans.needs(flag, "Custom roles", "are")` gives "Custom roles are part
     of the Pro plan".
   - `GET /api/v1/plans` gives it to the app (signed-in users; there is nothing secret in it), and
     Settings › License and the notes beside paid features render it.
   - `docs/plans.md` holds the tables between two markers, written by
     `python -m kubeiq.auth.plans --write ../docs/plans.md`. A test fails while they differ. The
     website builds its pricing page from that document.
4. **Pro: $30 a month, one price per install**, unlimited projects, 25 clusters, custom roles, SAML
   and LDAP sign-in, roles by group, support by email. **Enterprise: contact sales**, unlimited
   clusters, activity export, retention and stream, a contract. No plan limits users (ADR 0038) and
   no plan meters AI.
5. **Planned features are in the list, marked planned.** The app and the document say "planned"
   beside them, so nobody buys a plan for something that is not there.
6. **The app links to one address for prices**, `PRICING_URL` in `auth/plan.py`. Checkout, sales
   contact and the waitlist belong to the website (ADR 0006), so the app never has to change when
   they do.

## Consequences
- A feature flag that is taken out of a plan in the list is taken from every license of that plan
  at the next update. Do not do that to paying customers: add, never remove.
- "Managed hosting" is no longer a license flag. KubeiQ Cloud is a service with a plan per
  organisation, not a feature a self-hosted key turns on.
- Limits in the list are defaults for new keys. A key keeps the limits it was signed with.
- The website must be rebuilt when the list changes; nothing checks that yet.
