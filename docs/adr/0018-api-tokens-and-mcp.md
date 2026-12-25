# 0018 — Personal API tokens and a read-only MCP server

- **Status:** Accepted
- **Date:** 2026-12-25

## Context
Engineers use AI tools (Claude Code, Cursor and others) that want cluster answers in the editor.
Today they hand those tools a kubeconfig, which gives away everything it can do. KubeiQ already has
what a safe gateway needs: projects and scopes, read-only tools, redaction and an activity log. Two
things were missing: a credential that is not the master key, and an MCP endpoint.

An MCP endpoint is a new way in. Its callers are programs steered by a model, and what they read
(logs, events, annotations) can be written by attackers.

## Decision

### Tokens
1. **Personal.** Every user creates, lists and revokes their own under Settings › API Tokens. A
   token acts as its user with the access that user has at that moment: leaving a project takes
   effect on the next request, and removing the user or resetting their password ends their tokens.
2. **Shown once, stored as a hash.** `kiqpat_` plus 43 random letters and digits (256 bits, so
   SHA-256 without a salt or stretching is enough). We keep the hash, the last 4 characters, the
   expiry and the last use (written at most once a minute). The prefix lets secret scanners find a
   leaked token, and KubeiQ's own redaction masks it.
3. **Expiry.** 90 days by default; 30 days, 1 year or never on request. At most 20 per user.
4. **Read-only, the only scope, enforced in one place.** `current_principal` refuses a token on
   every route that is not GET unless the route is marked `@reads`. Two are: starting an
   investigation, and MCP. A route added later is closed to tokens until someone marks it, and a
   test walks every route to prove it. Two more central checks cover GET routes with weight:
   `Access.can("edit")` is always false for a token (this stops container files and downloads), and
   `require_admin` refuses tokens, admins' tokens included.
5. **So a token may not:** create, list or revoke tokens; change a cluster, open a terminal or read
   container files; use anything only admins can (settings, users, projects, the activity log),
   even to read it; change a password or preferences; or chat with the model. A token is not
   accepted as a cookie, and a session is not accepted as a token.

### MCP
6. **`POST /api/v1/mcp`**, streamable HTTP, on the API's origin, so the existing Caddyfile serves it.
7. **The official `mcp` Python SDK**, its low-level server and session manager. It was already
   installed (LiteLLM imports it), so it adds no dependency. It speaks both the 2026-07-28 protocol
   and the older handshake that many clients still use; doing both by hand would be a protocol to
   maintain. We use neither its decorators nor its auth: a FastAPI route checks the caller with the
   same dependency as every other route, then hands the request over.
8. **Stateless, JSON answers.** There is no session id to steal, fix or outlive a revoked token:
   each request is checked on its own. GET and DELETE answer 405. The cost is no server push, which
   no tool here needs.
9. **Only a personal token opens it.** Cookies are refused, so a web page cannot use a signed-in
   browser. The master key is refused, because it does not belong in an AI tool's config.
10. **Origin.** A request with an `Origin` is refused unless the origin is in
    `KUBEIQ_CORS_ORIGINS`. We do not compare it with `Host`: under DNS rebinding both carry the
    attacker's name. `Host` itself is not checked, since KubeiQ does not know every name it is
    reached by, and a rebinding page has no token to send.
11. **Limits.** 64 KiB per request, 120 requests a minute per token, 20 investigations per 10 minutes
    per user, about 24,000 characters per answer. A scan of the same scope that is still running is
    reused. `investigate` waits up to 45 seconds, under common client timeouts, then hands back an
    id. The daily model budget applies as in the app.
12. **Same checks, no new cluster access.** Tools call the app's own route functions and the
    assistant's `ScopedTools`. Unknown and forbidden clusters get the same answer. Arguments are
    validated names: never a path segment such as `..`, never a selector.
13. **Redacted by structure.** Every answer passes `redact_object`, which also masks what plain text
    redaction misses: `{name: DB_PASSWORD, value: ...}`, `--password` followed by its value, JSON
    inside annotations. Secrets are fetched as metadata only.
14. **Cluster text is data.** Every successful answer starts with a line saying so, and the server's
    instructions and the tool descriptions repeat it. Fix commands are described as suggestions to
    show the user. This lowers the risk of prompt injection and does not remove it; what limits the
    damage is that no tool here can change anything.
15. **Audit without a flood.** Every investigation is recorded. Other tools are recorded the first
    time in an hour per token, tool, cluster and namespace; refusals once an hour per token and
    tool. An agent makes dozens of small reads per question, and a row for each would bury the
    entries that matter. Creating and revoking tokens is always recorded.

## Consequences
- People can revoke one tool's access without touching anything else.
- A token used against the REST API gets what the app shows its user, and the app does not mask log
  lines or ConfigMap values. Only the MCP tools do.
- The activity log says who used which tool where in an hour, not every single read. The hour's
  memory is per process: a restart, or a second replica, records again.
- Users cannot be disabled yet, only removed. When that arrives, `tokens.authenticate` must check it.
- A write scope would need its own decision: confirmation (ADR 0009) has no place in a token.
