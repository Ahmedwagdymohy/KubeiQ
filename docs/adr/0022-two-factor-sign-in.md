# 0022 — Two-factor sign-in

- **Status:** Accepted
- **Date:** 2026-12-25
- **Extends:** ADR 0008 (users, master key, sessions)

## Context
KubeiQ shows clusters, holds model keys and, when changes are on, can restart and delete things. A
user with a password is one leaked password away from all of that. Google accounts bring their own
second step (ADR 0013); password accounts had none. Two-factor is a safety feature, so it is core
and free.

## Decision

### The second step
1. **TOTP (RFC 6238)** with the values every authenticator app supports: SHA-1, 6 digits, 30
   seconds. It is about fifteen lines of standard library in `auth/two_factor.py`, tested against
   the RFC's own vectors, so there is no dependency for it. A code from one step before or after
   the server's time is accepted.
2. **Turning it on** needs the password again, then a first code from the app. The secret is
   encrypted with `settings/crypto.py`, shown only during setup, and an unfinished setup expires
   after 15 minutes. The user's other sessions end, because a password alone opened them.
3. **Ten backup codes**, shown once. Each has 79 random bits, so a plain SHA-256 is enough
   (as for API tokens, ADR 0018), and using one deletes it. New codes, and turning two-factor off,
   need the password and a code. Password guesses inside a session are limited too.
4. **One new dependency, `segno`**, draws the QR code on the server. It is pure Python with no
   dependencies of its own. The alternatives were an outside service, which would see the secret,
   or our own Reed-Solomon encoder. The browser gets the squares, not an image.

### Between the two steps
5. **The right password is not a session.** `/auth/login` answers 202 with
   `{"two_factor_required": true}`, nothing about the account, and a cookie (HttpOnly,
   SameSite=Strict, only for `/auth/login`) that names a row in `sign_in_challenges`. It lives 5
   minutes, works once, and a new attempt replaces it. `/auth/login/code` takes the user from that
   row, never from the request. A password change or reset, a two-factor reset and removing the
   user all end it.
6. **No replay.** The time step of the last used code is stored, and the database accepts only a
   later one, in one conditional update. That covers two requests at the same moment. A code used
   for anything (setup, sign-in, turning off) is spent for everything. A used code and a wrong one
   get the same answer.
7. **Attempts are counted in the database, per user, before the code is looked at.** Starting the
   sign-in again, sending guesses in parallel or restarting KubeiQ gives no extra guesses, and
   backup codes share the count. The fifth wrong code in a row locks for 5 minutes, and each
   further one doubles that, up to an hour. At one guess an hour, a year of guessing finds a code
   with a chance under 3%. A right code clears the count.
8. Every candidate is compared with `hmac.compare_digest`, without stopping at a match.

### Who is asked
9. **Google accounts are not.** Google checks its own second step, and KubeiQ has no password to
   protect. But a user who has a password *and* turned two-factor on is asked for the code after
   Google as well; otherwise Google would be a way around it.
10. **The master key never is.** It is the way back into an install where every admin lost their
    phone. It is a long random key on the server, not a password people choose, and whoever can
    read it there can read the database too. Protect it accordingly.
11. **Personal API tokens are not affected** (ADR 0018). They run in scripts where nobody can type
    a code, they only read, and creating one needs a full session, so the second step was passed
    or was not asked of that user. Turning two-factor on, or resetting it, leaves tokens alone.
    Resetting the password revokes them.
12. **An admin can reset two-factor** for someone who lost their phone and codes. It is audited
    and ends their sessions. Nobody can reset their own this way, or a borrowed admin session could
    skip the password and the code.
13. **An admin can require it** of everyone with a password (Settings › Sign-In, off by default).
    It applies from the next sign-in: that session is marked `setup_only`, and `current_principal`
    refuses every route that is not marked `@before_two_factor` (who am I, and the setup). A route
    added later is closed, and a test walks all of them. Sessions opened before the rule run until
    they expire. While it is required, nobody can turn two-factor off.
14. **Passwords and two-factor are separate.** Changing or resetting a password leaves two-factor
    on. The app says so.

### Audit
15. Turning on and off, new backup codes, resets and the rule are recorded, with refused attempts.
    So is a right password that waits for a code: when no sign-in follows, someone knows the
    password. Sign-ins say whether a code or a backup code was used.

## Consequences
- Users and sessions from before the upgrade keep working; nobody is asked until they turn it on
  or an admin requires it.
- `/auth/login` can now answer 202. Scripts should use API tokens rather than sign in.
- Someone who knows a user's password can keep the second step locked by guessing. The user's open
  sessions keep working, and an admin's password reset ends it, because the first step then fails.
  The lock itself then runs out within the hour, or an admin resets two-factor.
- If `KUBEIQ_SECRET_KEY` changes, codes from the app stop working (they never let anyone in by
  mistake). Backup codes still work, and an admin can reset two-factor.
- If the server's clock is wrong by more than 30 seconds, codes fail for everyone. The master key
  still works.
- TOTP can be phished: a fake page can pass a code on as it is typed. Passkeys would fix that and
  would need their own decision.
