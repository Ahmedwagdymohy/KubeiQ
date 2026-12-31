# MCP Sources

Let investigations read from your other systems. Monitoring, ticket and document systems now
come with MCP servers. Add one, allow the tools the AI may call, and a diagnosis can cite what
that system knows: the alert that fired, the deploy in the ticket.

It needs an [AI model](ai-model.md). Without one, nothing here is used.

## Add a Server

1. Open **Settings › MCP Sources** (admins).
2. Enter a **Name**. The AI and the activity log call the server by it.
3. Enter the **Address** of the MCP server, for example `https://grafana.example.com/mcp`.
4. If the server needs a sign-in, enter the **Sign-In Header** (usually `Authorization`) and the
   **Header Value**, for example `Bearer <token>`. Use a token that can only read.
5. Select **Add Server**. KubeiQ connects and lists the server's tools.

No tool is allowed yet, so investigations do not use the server.

| What | Rule |
|------|------|
| Kind of server | MCP over HTTP (streamable HTTP). Servers that run as a command (stdio) are not supported: KubeiQ starts no programs |
| Address | `https://`, or `http://` inside your network. Never a cloud metadata address. No user name or key in the address |
| Header value | Stored encrypted and never shown again. A new address needs it again |
| How many | 10 servers |

## Allow Tools

Each tool is listed with what the server says about it and the arguments it takes.

1. Tick the tools the AI may call.
2. Select **Save Allowed Tools**.

- **Only tools that read can be allowed.** A tool the server does not mark as read-only shows
  **May change things** and cannot be ticked.
- **A tool that changes loses its tick.** If the server later changes a tool's name, description
  or arguments, KubeiQ stops calling it and shows **Changed on the server**. Read it and allow
  it again. **Check Again** asks the server for its current list.
- What the server says about a tool is the server's text. Read it as you would read a stranger's.
- Everyone who may read an investigation sees what a tool returned to it. Allow only tools whose
  answers all of them may see.

## What Happens in an Investigation

When the cluster alone does not explain a problem, the AI can call an allowed tool. The steps
show **Asking Grafana: alerts**, and the diagnosis names the system in its evidence.

- At most 6 calls per investigation, 20 seconds each. A server that is slow or down fails the
  call, not the investigation.
- Answers are cut to 4,000 characters, with passwords, tokens and keys masked, and are given to
  the AI as data from outside.
- The AI's arguments are checked against the tool's description of them. Anything that looks like
  a secret is not sent.

## What Is Recorded

**Settings › Activity** records every server added, edited and removed, every change of the
allowed tools, and every call: the server, the tool, the investigation and whether it worked.
The names of the arguments are recorded, not their values.

## What Can Go Wrong

| Message | Cause and fix |
|---------|---------------|
| `It could not be reached` | The address is wrong, or KubeiQ cannot reach it from where it runs |
| `It refused the sign-in (401)` | The header or its value is wrong. Edit the server and enter it again |
| `It answered with a redirect, which KubeiQ does not follow` | Enter the address the redirect leads to |
| `It did not answer like an MCP server` | The address is not an MCP endpoint. Many servers use `/mcp` |
| `Plain http is only allowed inside your network. Use https` | The address is public and not encrypted |
| `Enter the headers again: they were saved for another address` | You changed the address. Enter the header value again |
| `... may change things, so the agent cannot be given it` | The server does not mark the tool as read-only |
| `... changed while you were looking. Review it again` | Select **Check Again**, read the tool, then allow it |
