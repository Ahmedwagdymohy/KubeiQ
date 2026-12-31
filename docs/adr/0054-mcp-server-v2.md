# 0054 — MCP server v2: more to read, proposals a person approves, sign-in from the tool

- **Status:** Accepted
- **Date:** 2026-12-31
- **Extends:** ADR 0018 (API tokens and the MCP server), ADR 0023 (Apply Fix), ADR 0024 (untrusted text)

## Context
A coding agent connected to KubeiQ could investigate and read. It could not see what changed, what
the security scan found or how a fleet is doing. It often knew the fix, because it has the
repository open, and had no way to hand it over except as text in a chat. Connecting it meant
copying a long-lived token into a file. And nothing told the agent when to use KubeiQ at all.

## Decision

### More to read
1. **Three read tools**, under the rules of ADR 0018 (the token user's access, redacted, bounded,
   marked as data): `get_health` (workload health of up to 20 clusters, 25 unhealthy workloads
   each), `list_changes` (the change journal of a namespace or workload, 40 at most, and
   `changed_before_it_started` inside `get_diagnosis`), `list_security_findings` (the last finished
   scan, 40 at most). The last one belongs to Cluster Security and is registered through
   `products/registry.py`: off with the product (ADR 0037).
2. **No tool for upgrade reports or cost.** KubeiQ has neither. A tool is added with the feature,
   not before it.

### Proposals
3. **A tool can propose one change. It can never apply one.** `propose_change` stores a proposal;
   `list_proposals` shows the caller's own. Both come with Cluster Doctor.
4. **A proposal is a typed change from a closed list**, not a manifest, a patch or a command: image
   tag or digest, probe port, memory or CPU value, Service selector, target port, autoscaler
   target, Ingress backend. The types and their limits are those of ADR 0023 (`fixes/change.py`):
   an image keeps its repository, a value has bounds. **An environment value is left out**: it may
   be a credential, the reviewer must see what they approve, and KubeiQ must not show or store one.
5. **It is bound to one incident of one investigation**, and its target must be that diagnosis's
   workload or an object the diagnosis names as affected or related. A tool cannot use an
   investigation of `web` to propose a change to `payments`.
6. **KubeiQ plans it on the live object when it is proposed** (`fixes/plan.py`), so a change that
   cannot be made is refused to the tool, not shown to a person. The summary a reviewer reads is
   KubeiQ's own sentence built from the typed values. **The reason is the tool's text**: cleaned
   (`security/text.clean`), redacted, 600 characters, shown in the app as a quote labelled "not
   checked by KubeiQ", and never given to a model as instructions (ADR 0024).
7. **Approving is Apply Fix.** A signed-in person opens the review: `fixes.service.review` with the
   proposed change in place of the rule's, so the same gate (`auth/changes.allow_change`), the same
   dry run bound to uid and resourceVersion, the same production confirmation, the same check
   afterwards and the same undo. Nothing about applying was written again.
8. **This widens item 4 of ADR 0023**, which said the typed change is "never a model's". It is now:
   never applied on a model's word. A change may come from the rules or from a proposal; in both
   cases the values are typed and bounded, the server builds the edit, and a person reads the dry
   run before anything is written.
9. **How it fits "API tokens only read" (ADR 0018).** A token still changes no cluster, no setting,
   no user and no other person's data. A proposal writes one row that belongs to the caller, the
   way `investigate` writes an investigation: a draft for a person. So:
   - there is **no new route a token can write to**. Proposals are made only inside the MCP
     endpoint, which is already `@reads`. The routes to review, apply and reject take a signed-in
     person (`SignedInUser`) and refuse every token;
   - the tool is marked `reads_only=False` in its annotations, so a client can ask its user first;
   - `tests/test_api_tokens.py` still walks every route, and `tests/test_proposals.py` asserts a
     token can neither review, apply nor reject.
10. **Who may do what.** Proposing needs the `investigate` permission in the namespace. Reviewing
    and applying need `fix` there, and Cluster Changes on. Rejecting is open to those and to the
    person whose tool proposed it.
11. **Bounded.** 10 open proposals per person, 10 proposals per 10 minutes, open for 7 days. The
    same change proposed twice is one proposal.
12. **Audited.** `fix.propose`, `fix.proposal.approve`, `fix.proposal.reject`, with the person, the
    cluster, namespace and target, and how the request came in (token or connected tool). The
    apply itself is audited by Apply Fix as before.

### Sign-in from the tool (OAuth)
13. **KubeiQ is its own small authorization server** for one resource, its MCP endpoint. A tool
    that gets 401 is told where the metadata is (`WWW-Authenticate` with `resource_metadata`,
    RFC 9728), reads the authorization server metadata (RFC 8414), registers itself (RFC 7591),
    sends the user to KubeiQ and exchanges a code (OAuth 2.1 authorization code with PKCE).
    `Authorization: Bearer <api token>` works as before.
14. **The person agrees in the app, with their own session.** The authorization endpoint is a page
    of the app (`/oauth/authorize`). It shows the tool's name as the tool's own claim, where the
    browser goes back to, and what the tool can and cannot do. The server checks the request before
    the page shows anything, and builds the address to return to; the page never does. The page
    cannot be framed and is not cached.
15. **Security over breadth:**
    - public clients only (`token_endpoint_auth_method: none`): no client secret to leak;
    - **PKCE with S256 is required**; `plain` is refused;
    - **redirect addresses match exactly**, as text. HTTPS on any host, plain HTTP only to this
      machine, app schemes from a short list or a reversed domain. No fragment, no user name, ASCII
      only, 5 per client. A request with an address that is not registered is never redirected;
    - **codes** live 60 seconds, work once and are stored hashed. A code used twice ends the
      connection it made;
    - **access tokens** (`kiqoat_`) live 1 hour; **refresh tokens** (`kiqort_`) rotate on every use,
      and an old one used again ends the connection. Both are stored hashed. A connection lasts 90
      days, then the person agrees again;
    - `state` goes back untouched; `iss` is sent (RFC 9207); `resource` (RFC 8707) must be this
      KubeiQ's MCP endpoint;
    - **the tokens are read-only and open only the MCP endpoint.** On any other route they are
      refused, even for reading. They follow the person's access like a personal token and stop
      with a password reset or the account;
    - registration is open, as the MCP flow needs, and bounded: 10 an hour per address, 500 in
      all, a registration nobody used is removed after 30 days. Registering gives nothing by
      itself: a person still has to agree;
    - all three prefixes are masked by `security/redaction`.
16. **Each person sees and removes their connected tools** in Settings, 20 at most. Connecting and
    removing are in the activity log.
17. **`KUBEIQ_MCP_OAUTH=false` turns it off**: no metadata, no registration, tokens only.

### Context file and registry
18. **Settings writes a context file** for Claude Code (a `CLAUDE.md` section or a skill) and Cursor
    (`.cursor/rules/kubeiq.mdc`), built from the tools this KubeiQ really offers (`mcp/context.py`).
    It holds no address and no token, so it can be committed.
19. **`integrations/mcp-registry/server.json`** describes the server for the MCP Registry. It is
    not published; the README there says how.

### Amended 2026-12-31, after a security review
The consent page was one click away from 90 days of read access as an admin: anyone could register
a tool named "Claude" with a website of their own as the return address and send an admin the
link. What changed:

- **Off by default.** `KUBEIQ_MCP_OAUTH` is `false` unless an admin sets it. While it is off,
  access tokens given earlier are refused too (401), not only new sign-ins.
- **Return addresses** (replaces the rule in 15): this machine (`localhost`, http or https) and
  app schemes always; https on another host only when an admin put the host on a list in Settings
  (`app_settings`, key `mcp_oauth`). Checked at registration and again at consent. A host is
  letters, digits, dots and dashes, or a bracketed IP; a backslash anywhere and a port that is not
  a number are refused.
- **The consent page** shows the name as the tool's own claim, when the tool registered and where
  it returns to, and warns when that is a website.
- **An admin proves who they are with the yes**: password, or two-factor code when it is on, or
  the master key for the built-in admin. An admin without a password in KubeiQ (Google, single
  sign-on) must have signed in within 10 minutes. What is typed is checked and dropped.
- **A no is sent only to this machine.** For a website the page says "Nothing was connected" and
  goes nowhere.
- **Admins see everyone's connected tools** and can remove any (`/settings/connected-tools`,
  audited as `auth.oauth.revoke`). This replaces "no admin view" under Not done.
- **Registration cannot be filled up.** A tool nobody connected is forgotten after a day, not 30;
  when 500 are registered, the oldest that nobody connected make room.
- **Any old refresh token ends the connection**, not only the one before the last. Refresh tokens
  of one connection start with the same random part, kept as a hash (`family_hash`).
- **Each reviewer of a proposal has a review of their own** (`fixes.proposal_id`); a second
  reviewer no longer takes the first one's away.
- **Metadata is sent with `Cache-Control: no-store`.** It names KubeiQ by the address of the
  request (`X-Forwarded-Host` included), so a cache in between must not keep it.
- Migration `p2f1_oauth`: `oauth_grants.family_hash`, `oauth_grants.returns_to`,
  `fixes.proposal_id`.

### Amended 2026-12-31, third review round
- **An admin without a password in KubeiQ cannot say yes** (replaces "must have signed in within
  10 minutes"). A fresh session proved nothing about who is at the keyboard. Google and
  single sign-on admins get `proof: "refused"` and a 403 on Allow; an admin with a password, or
  the master key, allows the tool. Sending the admin back through the provider was the other
  choice; refusing is simpler and has no flow of its own to get wrong.
- **App schemes are a named list** (replaces "app schemes always"). The list starts with
  claude, cursor, jetbrains, vscode, vscode-insiders, windsurf and zed, and an admin edits it
  next to the hosts (`app_settings` key `mcp_oauth`, `app_schemes`;
  `PUT /settings/connected-tools/schemes`, audited as `settings.mcp_oauth`). A scheme that only
  looks like a reversed domain is refused: any app on the machine could have claimed it.
  Browser and system schemes cannot be added. Checked at registration and again at consent.
- **A registration younger than 10 minutes never makes room.** Otherwise 500 registrations
  could remove the tool a person is just agreeing to. When the list is full and nothing older
  can go, registering answers 429. So a flood can delay new tools by up to 10 minutes, with
  10 registrations an hour per address: a known limit.
- **The 401 of `/mcp` carries `Cache-Control: no-store`**, like the metadata it points to.

## Not done
- **Tools that run in a web page** cannot use the OAuth routes: they answer without CORS headers.
- **Client ID Metadata Documents** are not read; a tool registers itself.
- **A loopback redirect must use the port it registered.** RFC 8252 lets the port differ; exact
  matching was kept. Tools register the port they listen on.
- **No scopes beyond `mcp:read`**, no per-tool consent.
- **Removing a host from the list does not end the tools already connected through it.** The admin
  list shows where each returns to, and removes them one by one.
- **A proposal cannot hold several changes**, an environment value, or anything outside the list.
- Tried against the MCP SDK's own OAuth client and a kind cluster. Not tried with Claude Code,
  Cursor or the MCP Inspector against a deployed KubeiQ.

## Consequences
- A coding agent can hand a fix to the team without holding any power over the cluster.
- A reviewer sees a second kind of fix on an incident. It is labelled, and the same review stands
  between it and the cluster.
- Four new tables: `change_proposals`, `oauth_clients`, `oauth_codes`, `oauth_grants`.
- A proxy in front of KubeiQ has to pass `/.well-known/oauth-*` to the API. The bundled Caddyfile
  does.
