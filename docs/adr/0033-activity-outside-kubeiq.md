# 0033 — Activity outside KubeiQ: export, retention and a live stream

- **Status:** Accepted
- **Date:** 2026-12-26
- **Builds on:** ADR 0009 (every change is recorded), ADR 0020 (license keys and the extension point)

## Context
The activity log is the safety record of KubeiQ and free core. Companies also have to hand it to an
auditor, keep it for a fixed time and collect it in their own system. Until now it was kept for ever:
nothing but **Clear Activity** in the Danger Zone deletes an event. That stays so without a license.

## Decision

### Where it lives
1. The code is in `ee/src/kubeiq_ee/audit/`, behind three license features: `audit-export`,
   `audit-retention` and `audit-stream`. `Extensions` got one field, `tasks`: functions that run
   beside the app. When the app stops they are cancelled and get 5 seconds to finish.
2. Settings and the stream's place are rows of `app_settings`, so there is no new table and a
   workspace reset removes them like every other setting.
3. Admins only, in person: API tokens are refused, for the export too.

### What leaves
4. The export and the stream use one shape and one filter. Secrets in the target and the detail are
   masked again. A failed sign-in with a name that no user has is written as `(unknown user)`,
   because people type their password into the wrong field. The cluster's answer about a Secret that
   could not be changed is left out. User names, cluster ids and object names stay.
5. In CSV a cell that starts with `=`, `+`, `-`, `@`, a tab or a line break gets a `'` in front, or a
   spreadsheet would run it. JSON Lines is exact.

### Export
6. Newest first, like the page, with its filters and a time range (the end is not included). Read in
   batches of 500 that continue after the last event, each its own short transaction, so an export
   of any size needs little memory and does not hold the database. An export is recorded before the
   first line is sent, with its range, filters and number of events.

### Retention
7. For ever, or 7 to 3650 days. An hourly task deletes in batches of 500 with a pause between them,
   and reads the license and the setting again before each batch.
8. **When the license ends (after its grace period), retention pauses and nothing is deleted.** The
   setting is kept and shown as paused. With a new license it deletes again what is older.
9. The newest sign-in of each user is never deleted: Settings shows it, and without one a user would
   be listed as invited.
10. **Retention waits for the stream.** An event that has not reached every destination that is on
    is not deleted, however old. Turning the stream off ends the wait.
11. Age is measured with the server's clock. A clock that is far ahead deletes too early. ADR 0020
    explains why KubeiQ does not store the time to notice this.

### Live stream
12. **Nothing runs in the request that makes an event.** A loop per destination (the receiver, the
    app's log) looks every 2 seconds for events after the last one that arrived. That number is
    stored after each delivery, so nothing is lost by a restart or an outage. An event can arrive
    twice; its `id` tells.
13. **The number, not the time, is the place**: two events of one moment have different numbers. Two
    things would still have made it skip events, and are closed:
    - Postgres numbers a row when it is written and shows it when it commits, so 8 can be seen before
      7. The loop waits until everyone who was writing to the table when it saw 8 is done.
    - SQLite used the numbers of deleted rows again, so after Clear Activity new events were "older"
      than the place. Migration 0030 turns that off.
14. **An event that is refused is tried again for ever and the ones after it wait.** Skipping it
    would be a silent gap. The wait grows from 5 seconds to 5 minutes, and Settings shows the error,
    since when, and how many events wait.
15. One HTTPS POST per event, with `X-KubeiQ-Signature: sha256=<HMAC of the body>`, as alert webhooks
    have. The address passes the checks of alert webhooks (private networks only with
    `KUBEIQ_ALLOW_PRIVATE_WEBHOOKS`, never loopback or metadata), and the connection goes to the
    address that was checked. No redirects, 10 seconds in all, the answer's body is not read.
16. The address and the secret are encrypted and write-only: some receivers take a key in the
    address. Settings and Activity show the host name only.
17. The first time it is turned on it starts with that moment; the export is there for what came
    before. Turned off and on again, or after a license ended and was renewed, it continues where it
    stopped. Removing the receiver forgets the place, and works without a license.

## Consequences
- Clear Activity also deletes events that have not been delivered. It is a deliberate act, and the
  clearing itself is delivered.
- Turning the stream off is recorded, but the receiver hears of it only when it is on again. A
  collector should raise an alarm when KubeiQ goes quiet.
- One event at a time means a few to some tens per second, which is far more than people produce but
  makes a long outage take a while to catch up.
- A transaction on Postgres that writes to the activity log and stays open holds the stream back.
- Receivers behind an outgoing proxy cannot be used, because a proxy looks the name up itself.
- With several backend processes each would deliver every event. KubeiQ runs one.
