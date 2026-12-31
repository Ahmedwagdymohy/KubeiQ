# MCP Sources

> **Preview.** MCP sources are tested against a stand-in server, not yet against the MCP servers of
> real products. Tell us what you find.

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
5. Leave **The AI may send any text to this server** off unless its tools need a query or a
   question. See [What a Tool Receives](#what-a-tool-receives).
6. Select **Add Server**. KubeiQ connects and lists the server's tools.

No tool is allowed yet, so investigations do not use the server.

| What | Rule |
|------|------|
| Kind of server | MCP over HTTP (streamable HTTP). Servers that run as a command (stdio) are not supported: KubeiQ starts no programs |
| Address | `https://`, or `http://` inside your network. Never a cloud metadata address. No user name or key in the address |
| Where it connects | To the address the name led to when KubeiQ checked it. The name is not looked up a second time |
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

## What a Tool Receives

**A tool you allow receives data about your clusters.** When the AI calls it, the arguments go
to that server, and the server may keep them. Allow only tools of systems you would give that
data to.

Each server has one of two settings:

| Setting | What the AI may send to its tools |
|---------|-----------------------------------|
| Names and times only (the default) | Names of workloads, namespaces, kinds, images and nodes, times, durations and numbers. One word each |
| Any text (**The AI may send any text to this server** is on) | Also log lines, messages and anything else an investigation read, for tools that take a query or a question. Passwords, tokens and keys are still never sent |

With names and times only, KubeiQ checks every argument before it leaves, whatever the AI was
asked to do. A call is not made when:

- it has an argument the tool's reviewed description does not name, or a list or an object where
  the description has none;
- a value is not one word, or is longer than 128 characters;
- a list has more than 8 values, or all arguments together are longer than 512 characters;
- an argument for a cluster, namespace, workload, pod, container, image or node holds a name
  that is not one of the investigation's own. KubeiQ knows such an argument by its name, for
  example `namespace`, `podName` or `node_names`.

This limits what can leave. It does not guarantee that no text from a log leaves: other
arguments, such as `service` or `query`, still take any single word, so a few words read in a
cluster can reach the server. Tick only tools of systems you trust with that.

A tool whose description points to its arguments from elsewhere (`$ref`) can only be called with
plain values in this setting, not with lists or objects.

Servers added before this setting existed have names and times only. If one of them has a tool
that takes a query, such as a PromQL or a search text, turn the switch on for that server.

## What Happens in an Investigation

When the cluster alone does not explain a problem, the AI can call an allowed tool. The steps
show **Asking Grafana: alerts**, and the diagnosis names the system in its evidence.

- At most 6 calls per investigation, 20 seconds each. A server that is slow or down fails the
  call, not the investigation.
- Answers are cut to 4,000 characters, with passwords, tokens and keys masked, and are given to
  the AI as data from outside.
- The AI's arguments are checked against the tool's description of them. Anything that looks like
  a secret is not sent.
- KubeiQ offers the server nothing back: it cannot ask KubeiQ's AI model a question, ask a
  person for input or read files.
- One answer may be 256 KB, however the server sends it. A larger one fails the call.

## What Is Recorded

**Settings › Activity** records every server added, edited and removed, every change of the
allowed tools, and every call: the server, the tool, the investigation and whether it worked.
The names of the arguments are recorded, not their values.

A call is recorded under the person who started the investigation or asked the question. Scans
that nobody started, from Watch or an alert, are recorded under `kubeiq`. So is an investigation
that was still waiting when KubeiQ restarted.

## Public Addresses Only

By default an MCP server may be inside your network, where the servers of monitoring and ticket
systems usually are. To make KubeiQ call MCP servers and [log sources](log-sources.md) at public
addresses only, set this in `~/kubeiq/backend/.env` and recreate the API:

```bash
KUBEIQ_ALLOW_PRIVATE_SOURCES=false
```

Addresses inside a private network, on this machine and link-local ones are then refused, for
servers already saved too. The check is made on the address the name leads to. Use it when
KubeiQ runs in a network that is not yours to explore.

## What Can Go Wrong

| Message | Cause and fix |
|---------|---------------|
| `It could not be reached` | The address is wrong, or KubeiQ cannot reach it from where it runs |
| `It refused the sign-in (401)` | The header or its value is wrong. Edit the server and enter it again |
| `It answered with a redirect, which KubeiQ does not follow` | Enter the address the redirect leads to |
| `It did not answer like an MCP server` | The address is not an MCP endpoint. Many servers use `/mcp` |
| `Plain http is only allowed inside your network. Use https` | The address is public and not encrypted |
| `... is not a public address, and this KubeiQ calls only public addresses` | `KUBEIQ_ALLOW_PRIVATE_SOURCES=false` is set, and the address is inside a private network or its name could not be found. KubeiQ does not say which. See [Public Addresses Only](#public-addresses-only) |
| `Its answer is too large` | The server sent more than 256 KB in one answer, or packed it. Ask the tool for less |
| `this system is given names, namespaces, kinds, times and numbers only` (in an investigation's steps) | The AI tried to send text to a server set to names and times only. If the tool needs a query, turn on **The AI may send any text to this server** |
| `Enter the headers again: they were saved for another address` | You changed the address. Enter the header value again |
| `... may change things, so the agent cannot be given it` | The server does not mark the tool as read-only |
| `... changed while you were looking. Review it again` | Select **Check Again**, read the tool, then allow it |
