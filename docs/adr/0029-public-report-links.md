# 0029 — A public link opens one cleaned copy of a report, and nothing else

- **Status:** Accepted
- **Date:** 2026-12-25
- **Extends:** ADR 0008 (sign-in and projects)

## Context
An incident report can be copied, downloaded or printed, but the people who need it (a customer, a
vendor, a manager) often have no account. Sending a link means that a KubeiQ route answers somebody
it does not know, with text from inside a cluster.

## Decision

### Who and whether
1. **Off for the whole install until an admin turns it on** (Settings › Shared Links). Turning it off
   stops every link at once and deletes the stored copies, so turning it on again revives none.
2. **Whoever may read the investigation may share it, viewers included.** A viewer can already copy
   the full report as Markdown and send it anywhere. A link holds less, expires, can be revoked and is
   recorded, so asking for the editor role would only push people to the worse way. The admin switch
   is the gate.
3. **API tokens cannot** make, list or revoke links: a token that leaked must not publish anything.
4. A person sees and revokes their own links, admins everybody's. Making one, revoking one and
   changing the switch are recorded in Activity.

### The link
5. **256 random bits, of which only the SHA-256 is stored** (`report_shares`). It is shown once. The
   prefix `kiqshr_` lets secret scanners and our own redaction recognise it.
6. **The token is in the fragment: `/shared#<token>`.** Browsers never send that part, so it is in no
   access log, proxy or `Referer`, and a chat app that previews the link gets an empty page. The page
   sends the token in the body of `POST /api/v1/shared-report`.
7. **It always expires:** after 1, 7 or 30 days. There is no "never". Expired copies are deleted when
   somebody makes or lists links, and at startup. A person can have 50 links.

### What is in it
8. **A copy made at that moment, not a view.** What the team writes or finds later does not leave.
9. **A list of fields that may leave, not a list of what may not** (`sharing/models.py`). A field added
   to the report later stays inside until somebody names it there. Left out: commands and checks (they
   name contexts and are for people with access), Team Memory with its notes and names, how it ended
   earlier, the link back to KubeiQ. The fix stays, in words.
10. **Issues, evidence and affected resources of namespaces the creator may not read are left out**,
    also when a scan of one namespace points at another.
11. **The text that stays is cleaned** (`sharing/snapshot.py`), after the redaction every report already
    went through: IP addresses, the cluster's API server, managed API server names, email addresses and
    the user names in "forbidden" messages. A cluster name loses its cloud account, project or user.
12. **What stays in on purpose:** names of workloads, namespaces and images, log lines, and what a model
    wrote. Without them the report says nothing, and no rule can tell which of them is confidential.
    The dialog says so and asks the person to read the page before sending it.

### The open door
13. **Unknown, malformed, expired, revoked, switched off, creator without access: the same 404** with the
    same text and headers. The creator and admins see which links no longer open.
14. Every answer of the route is `no-store`, `noindex` and `no-referrer`. So is the page.
15. **60 requests a minute per address and 1,200 for everybody.** The token cannot be guessed; the limit
    keeps the route from being used to load the database. It is counted per process.
16. **The route looks at nothing but the token**: no cookie, no API token. The link's token opens no other
    route. A test walks every route as a stranger, so a new public one has to be named there.
17. **The page is outside the app**: no sign-in check, no app shell, no call but that one, sent without
    cookies also when the reader is signed in. Everything is drawn as text; nothing in a report becomes
    markup or a link.

### Losing access
18. **A link stands on its creator's access**, checked each time it is opened. Taken out of the project,
    or the project loses the namespace: the link stops, and works again if the access comes back before
    it expires. The list says that it does not open. The same goes for a company account whose identity
    provider has to vouch for it again (ADR 0031).
19. **Removing the person or resetting their password deletes their links**, as it does their sessions
    and API tokens. **Removing the cluster deletes the links about it**, as it does Team Memory.

## Consequences
- Whoever has the link can read the copy and pass it on. Revoking stops the link, not what was read.
- People behind one proxy share a limit. KubeiQ behind a second proxy that hides addresses gives every
  reader the same one.
- Deleting an investigation is not something KubeiQ offers; if it is added, its links must go too.
- Cleaning works on patterns. An unusual host name or a person's name in a log line stays in.
