# 0020 — Offline license keys and the extension point for `ee/`

- **Status:** Accepted. Amended by ADR 0080: what each plan includes is in `auth/plans.py`, and a license gets its plan's features from there
- **Date:** 2026-12-25
- **Builds on:** ADR 0001 (open core), ADR 0006 (one platform), ADR 0012 (free plan limits)

## Context
The free limits (3 users, 1 project, 3 clusters) were constants with no way up, and ADR 0001 left
open how commercial code plugs into the core. KubeiQ is self-hosted, often on networks with no way
out, and promises that nothing leaves them. What each plan includes was decided earlier: Watch,
alerts, reports and the activity log are free core. Pro adds users, projects, clusters and custom
roles. Enterprise adds SSO, audit export and retention, per-team AI keys and managed hosting.

## Decision
1. **One extension point.** Core defines what an extension may add in `core/extensions.py`: a
   `PlanSource` (limits and feature flags, `auth/plan.py`) and API routers, mounted for signed-in
   users. At startup core looks for one optional package by name in `ee/src` next to `backend/` and
   calls its `register(extensions)`. No core file imports it; a test checks every import. The point
   grows by one field when a feature needs it, not before.
2. **Without `ee/`, KubeiQ is the free plan.** A test starts a copy of the backend that has no `ee/`
   beside it, and CI runs the whole backend suite on Postgres after deleting the folder. If `ee/` is
   there but broken, startup fails instead of quietly dropping to Free.
3. **A license is a signed text**: `kql1.<key id>.<license>.<signature>`. The license is JSON:
   id, customer, plan, limits (users, projects, clusters; `null` = unlimited, a missing one is an
   error), features, issue date and last valid day. The Ed25519 signature covers everything before
   it and is checked before the JSON is read. The algorithm is fixed by the `kql1` prefix, so there
   is nothing to negotiate, which is why this is not a JWT.
4. **Checked offline, always.** KubeiQ compares the signature with the public keys in
   `ee/src/kubeiq_ee/licensing/keys.py`. It never calls anyone, so a license cannot be revoked
   early; the end date is the only limit on it.
5. **Trusted keys live in the code and nowhere else.** No environment variable, setting, file or
   API changes them. If an operator could name their own public key they could sign their own
   license, and a leaked or malicious setting could do it for them. Tests make a key pair when they
   run and pass it to `register()` as an argument. Someone who edits the source can of course change
   the list; that is a breach of `ee/LICENSE`, not something code can stop.
6. **The list ships empty** until the production key pair exists. While it is empty no license key
   is accepted and Settings does not offer the form. Several keys can be trusted at once, by key id,
   so keys can be replaced.
7. **Adding a key**: Settings, License (admins; encrypted, write-only, in the activity log, refused
   attempts included) or `KUBEIQ_LICENSE_KEY`. The saved one wins, like every other setting. A key
   that cannot be used is refused with the reason and leaves the current one in place; a stored one
   that stopped working never stops KubeiQ from starting.
8. **Limits stop adding, nothing else.** A license never gives less than Free. After its last day
   everything stays on for 14 days, with a notice in Settings and on Overview for admins. Then the
   free limits and features apply: nobody is signed out, removed or hidden, no cluster stops
   working, and existing projects can still be edited. Only adding more than Free allows is refused.
9. **Dates are compared with the server's clock on every check and nothing about time is stored.**
   An end date therefore works without a restart, and a clock that was wrong does no lasting harm:
   - A clock from before the license was issued is certainly wrong, because the signature proves
     the license exists. The license stays on and a notice names the clock. One day of difference
     is allowed for time zones.
   - A clock far ahead makes the license look ended. The message says what the clock says, and
     setting it right brings the license back.
   - Setting the clock back on purpose is not detected. Remembering the latest date seen would
     catch it, but one wrong jump ahead would then lock out an honest customer.
10. **The backend image contains `ee/`**, so a license needs no other download (ADR 0006). The
    Dockerfile takes it from an optional second build context named `ee`, which Compose and the
    release workflow pass. `docker build backend` alone gives a core-only image.

## Consequences
- Paid features go into `ee/src/kubeiq_ee`, use `plan.has_feature("<name>")` and register through
  `Extensions`. The names are listed in `ee/tools/license_tool.py`. None is built yet: today a
  license raises the limits.
- A paid way to sign in (SSO) must keep existing users able to sign in after a license ends, or
  point 8 is broken. That feature has to decide how.
- Whoever holds the private key can sign licenses for every install. It is made and used offline
  with `ee/tools/license_tool.py`, which refuses to save it inside a repository. If it leaks, the
  fix is a release without that public key, and new keys for every customer who had one.
- The license in use is held in memory by the one backend process. Several backend replicas would
  each have to reload it when it changes.
- `ee/LICENSE` is still a placeholder. It asks for a subscription for production use of `ee/`,
  while the published image contains `ee/` for free users too, so its final text must allow running
  the image without a license.
