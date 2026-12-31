# 0047 — Chat bot for Slack and Teams, and the interface for approving in chat

- **Status:** Accepted
- **Date:** 2026-12-31
- **Builds on:** ADR 0008 (projects), 0009 (cluster changes), 0040 (untrusted text)

## Context
Incidents are discussed in chat. KubeiQ could post there (Notifications) but could not be asked
anything there. A bot raises three questions that the app never had: who is asking, what may a
channel full of people see, and how does a press of a button in someone else's product become a
change in a cluster. The last one is for a later phase (automatic fixes), but its shape has to be
decided now, because the bot is the part that will carry it.

## Decision

### Reading
1. **A channel is tied to a project, and reads as a viewer of it.** Admins map Slack channels (and
   one Teams team) to a project. Whoever is in the channel sees what a viewer of that project sees.
   No per-person check for reading: a result is posted where the whole channel reads it anyway, so
   the channel is the audience, and the admin decides which project that audience may see.
2. **Commands are the same for every chat tool** (`chatbot/commands.py`): `diagnose [cluster]
   [kind/name] [-n namespace]`, `link <code>`, `help`. Slack and Teams differ only in how a request
   is proven and how an answer is said (`chatbot/slack.py`, `chatbot/teams.py`).
3. **Nothing but the tool's own signature opens the bot.** Slack: HMAC over the time and the body,
   five minutes. Teams outgoing webhook: HMAC over the body. KubeiQ's own keys open none of it.
4. **Slack needs only a signing secret; a bot token adds threads.** Without a token the result is
   the answer to the slash command. With one, the summary is a message, each diagnosis is in its
   thread, and a mention in that thread is a question about that investigation.
5. **Questions are answered from the investigation alone.** With no model: the matching part of the
   diagnosis. With a model: the model gets the diagnosis and no tools, because there is no person
   whose access a live look could be checked against.
6. **Teams is an outgoing webhook.** No app registration, no Azure bot. The price: only what is
   answered within seconds is shown, so a slow scan answers with its link and `result` fetches it.
7. **A scan from chat is a person's scan**, not an alert's: it has no origin, so Alert Intake neither
   counts it nor joins it.
7a. **Starting a scan needs a linked KubeiQ user; reading does not.** (Changed after an independent
   review.) A scan costs cluster work and model money, and "anyone in the channel" is whoever
   Slack lets in. The scan is recorded under the linked user's name. Guests and people from other
   organisations (Slack Connect) only read, unless an admin allows more. This covers scans,
   decisions on requests and questions in a thread. Slack is asked who someone is after its
   request was answered (it waits three seconds), in the task that does the work, and what it
   said is kept ten minutes. When Slack does not say (no bot token, no `users:read` scope, not
   reachable) nothing is started and the person is told why: not knowing is a no.
7b. **Limits are per channel and counted in the database**: 6 scans a minute, 12 an hour and 60 a
   day; 20, 60 and 300 questions. The hourly and daily numbers are settings. In Teams the key is
   the channel's id, not the conversation id, which also names the thread. A request is written
   first and counted after, so a burst never passes a limit; some of a burst may be refused that
   would just have fitted.
7c. **One workspace, one app.** The Slack workspace id and app id are saved (entered, or learned
   from the first signed request) and any other is refused. A signing secret alone does not say
   which workspace a request is from when an app is distributed.

### Approving (the interface, `chatbot/approvals.py`)
8. **Two halves with one seam.** A feature that wants something approved registers a kind with two
   functions and calls `request`:

   ```python
   approvals.register(kind, lookup, handler)      # once, at start-up
   await approvals.request(session, ApprovalRequest(kind=..., id=..., cluster_id=...,
       namespace=..., permission="fix", title=..., summary=..., command=..., expires_at=...))
   ```

   - `lookup(session, id) -> ApprovalRequest | None`: the request as the feature knows it now.
   - `handler(session, Decision) -> Outcome`: do it, or refuse; `Outcome.message` is said in chat.
   - `request(...) -> int`: how many channels were asked. 0 means "ask in the app instead".
9. **The bot checks everything that is chat's to check, before the handler hears of it:** the press
   is signed by Slack; the request still exists and has not expired (asked from `lookup`, not read
   from the message); the channel is one that may see the request's cluster and namespace; the
   person linked their chat account to a KubeiQ user; and that user holds `permission` there today.
   Every press is recorded in Activity under the KubeiQ user's name, refused ones too.
10. **A button names the request and nothing else** (`{"kind", "id"}`). What would be run is read
    from KubeiQ by the handler. Text that travelled through a chat tool never decides what is run.
11. **The handler keeps its own rules.** The bot does not know about the admin switch for cluster
    changes (ADR 0009) or about dry runs: the feature that changes a cluster enforces them, as it
    must for the app's own button.
12. **Identity is an explicit link.** A signed-in user makes a one-time code (10 minutes, one use)
    and sends `/kubeiq link <code>` from chat. No matching by email: it would need another Slack
    scope and would trust Slack's directory to say who a KubeiQ user is. A personal API token cannot
    make a code, and neither can the built-in admin, whose rights are the master key's. Codes are
    kept in the database as hashes. A link points at the user's id as well as the name, so it ends
    with the user, and a person can list and remove their own links.

Nothing registers a handler in this release, so nothing can be approved from chat yet.

## Consequences
- Anyone in a connected channel can read results of its project. That is intended and said plainly
  in the guide and in Settings. Starting a scan takes a linked account.
- Approvals work in Slack only: Teams outgoing webhooks have no buttons. A Teams approval needs a
  registered Teams app and is a later decision.
- Link codes, limits and wrong-code counts are rows (`chat_link_codes`, `chat_events`, migration
  `p1_03`), so several API replicas agree. What Slack says a user is (member or guest) is kept in
  each process for ten minutes.
- A Teams outgoing webhook signs no time, so a captured message can be replayed. It can only ask
  again what was asked, within the channel's limits.
- KubeiQ must be reachable from Slack. Socket Mode, which would remove that, needs a long-lived
  outbound connection and is not built.

## Limits, stated plainly
- An app installed in several Slack workspaces: the first workspace to send a signed request is
  the one saved, until an admin changes the Workspace ID in Settings.
- Slack and Teams turn a bare address in a message into a link. KubeiQ removes addresses the
  evidence never showed, and cannot stop the chat tool from linking the ones that remain.
- Teams has no notion of a guest in what it sends an outgoing webhook, so the guests setting is
  Slack's only. In Teams a scan still needs a linked KubeiQ user.

Tested with requests signed the way Slack and Teams document, and the Teams path was run against a
real KubeiQ and a real kind cluster. Not installed in a real Slack workspace or Teams team. Slack's
answers to `chat.postMessage` and to `response_url` were stood in for in tests.
