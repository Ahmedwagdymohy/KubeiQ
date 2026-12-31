# API Tokens and MCP

Let your AI tool ask KubeiQ about your clusters, without giving it a kubeconfig. KubeiQ is an MCP
server: Claude Code, Cursor and other tools that support MCP can investigate, read incidents,
logs and objects through it. You connect a tool by signing in from it, or with a personal API
token.

## Create a Token

1. Open **Settings › API Tokens**.
2. Enter a **Name** that says where you will use it, for example `Claude Code on my laptop`.
3. Pick when it **Expires after**: 30 days, 90 days (the default), 1 year or **Never**.
4. Select **Create Token** and copy it. It is shown once.

Each token shows when it expires and when it was last used. **Revoke** stops it right away. You
can have up to 20.

### What a Token Can Do

A token acts as you and only reads.

| A token can | A token cannot |
|-------------|----------------|
| Read the clusters and namespaces your projects cover | Read anything your projects do not cover |
| Start investigations | Change a cluster, open a terminal, or browse and download container files, even if you are an editor |
| Connect an AI tool | Open or change settings, users, projects or the activity log, even if you are an admin |
| | Create, list or revoke tokens |

It follows your access: when a project changes, so does the token. It stops working when it
expires, when you revoke it, when an admin resets your password and when your account is removed.

## Connect an AI Tool

**Connect an AI Tool**, on the same page, has the setup for your tool with your KubeiQ's address.
There are two ways, and both give the tool the same reach. A token always works. Signing in from
the tool is off until an admin turns it on.

### Sign In From the Tool

> **Preview.** Sign-in is tested with the MCP SDK's own client, not yet with every AI tool.
> Tokens are the proven way to connect.

An admin turns this on with `KUBEIQ_MCP_OAUTH=true` and a restart. Then there is nothing to copy
or store. Give the tool only the address:

```bash
claude mcp add --scope user --transport http kubeiq https://kubeiq.example.com/api/v1/mcp
```

In Claude Code, type `/mcp`, pick `kubeiq` and choose to authenticate. Cursor and other tools that
support MCP sign-in (OAuth) ask on their own. Your browser opens KubeiQ, which names the tool and
says what it can and cannot do. Select **Allow** and the tool is connected.

- The page shows the tool's **Name**, when it **Registered** and where it **Returns to**. The
  tool chose the name itself and KubeiQ cannot check it: anyone can call a tool "Claude". Allow it
  only when you started this yourself, from the tool, a moment ago. Never because a link or a
  message brought you to the page.
- **Admins confirm who they are** before **Allow** works: the password, a code from the
  authenticator app when two-factor is on, or the master key for the built-in admin. An admin who
  signs in with Google or a company account has no password in KubeiQ and cannot allow a tool:
  the page says so. An admin with a password does it, or you sign in with the master key.
- **Cancel** connects nothing. A tool on your computer is told; a website is not.
- The tool appears under **Connected tools**. **Remove** stops it right away.
- KubeiQ asks you again after 90 days. You can connect up to 20 tools; the oldest makes room.
- A connected tool opens only the MCP address, not the REST API.
- Behind your own proxy or ingress, send `/.well-known/oauth-*` to the KubeiQ API as well. The
  proxy that comes with KubeiQ does it.

Not supported yet: tools that run inside a web page and sign in from there, and tools that
identify themselves with a metadata address in place of registering.

#### For Admins

**Settings › API Tokens › Everyone's AI Tools** is for admins only.

- **Websites tools may return to.** A tool on a person's own computer (Claude Code, Cursor) needs
  nothing here. A tool that runs on a website is refused until you add its host, for example
  `claude.ai`. Add only sites you trust: the person is sent there with the access. Names are
  exact, with no wildcards; `host:port` allows another port than 443. Removing a host stops new
  connections through it; remove the tools already connected in the list below.
- **Desktop apps tools may return to.** A desktop tool is opened through a link of its own, such
  as `cursor://`. The list starts with `claude`, `cursor`, `jetbrains`, `vscode`,
  `vscode-insiders`, `windsurf` and `zed`. Add the scheme of another app you trust, or remove the
  ones nobody uses. A scheme that is not listed is refused, whatever it looks like. A tool that
  returns to `localhost` (Claude Code) needs no entry.
- **Connected by people** lists every person's tools: who, the tool's name, where it returns to,
  when it was connected and last used. **Remove** ends one right away and is recorded in Activity.
- `KUBEIQ_MCP_OAUTH=false` (the default) turns signing in from a tool off. Tokens still work. Tools
  connected while it was on stop working at once, and work again if you turn it back on.

### With a Token

Select **API token** and the setup has the token filled in right after you create it.

**Claude Code**: run this once, then check it with `/mcp`.

```bash
claude mcp add --scope user --transport http kubeiq https://kubeiq.example.com/api/v1/mcp --header "Authorization: Bearer <api-token>"
```

**Cursor**: add this to `~/.cursor/mcp.json`.

```json
{
  "mcpServers": {
    "kubeiq": {
      "url": "https://kubeiq.example.com/api/v1/mcp",
      "headers": { "Authorization": "Bearer <api-token>" }
    }
  }
}
```

**Other tools** need the address, `https://<your-kubeiq>/api/v1/mcp` (streamable HTTP), and the
header `Authorization: Bearer <api-token>`.

Then ask, for example: "Use kubeiq to find out why payment keeps restarting."

## What Your Tool Can Ask

| Tool | What it returns |
|------|-----------------|
| `list_clusters`, `list_namespaces` | What you may read |
| `investigate` | What is broken in a cluster, namespace or workload, and why. Runs a scan and waits up to 45 seconds |
| `get_investigation` | The result of a scan that took longer |
| `list_incidents` | What Watch found: open incidents and recently resolved ones |
| `get_diagnosis` | One incident in full: root cause, evidence, fix commands, and how earlier times ended |
| `get_health` | Workload health per cluster: how many fail, and which |
| `list_changes` | What changed in a namespace or on a workload: images, replicas, configuration, with before and after |
| `list_security_findings` | What the last security scan found, most severe first |
| `propose_change`, `list_proposals` | A fix for a person to review, and the proposals you sent. See [Proposed Changes](#proposed-changes) |
| `find_problem_pods`, `list_workloads`, `get_events` | Pods in trouble, workloads and events |
| `get_pod_logs` | Recent log lines: errors and the tail |
| `search_objects`, `get_object` | Objects by name, and one object in full |

`investigate`, `get_investigation`, `propose_change` and `list_proposals` come with Cluster Doctor,
`search_objects` and `get_object` with Cluster Manager, `list_security_findings` with Cluster Security. Your tool does not see them when [that product is not turned on](install.md#choose-products).

If KubeiQ has an AI model, `investigate` uses it like a scan in the app does, within the same
daily token budget.

There is no tool for Cluster Cost or Upgrade Advisor yet: open those in the app.

## Proposed Changes

Your coding agent often knows the fix: it has the repository open. It still cannot change a
cluster through KubeiQ. It can propose one change for an incident, and a person decides.

1. The tool calls `propose_change` for an incident of an investigation, with one change and a
   short reason.
2. The proposal appears on that incident in **Cluster Doctor**, marked as proposed by an AI tool,
   with the tool's reason shown as the tool's own words.
3. Someone who may apply fixes in that namespace selects **Review Change**. The cluster tries the
   change without saving it and shows the exact difference.
4. **Apply Change** applies it like [Apply Fix](cluster-changes.md#apply-a-fix-from-cluster-doctor): **Cluster Changes** must be on, it
   is recorded, checked afterwards and can be undone. **Reject** closes it.

What a tool can propose is a short list: a container's image tag or digest (never another
repository), a probe port, a memory or CPU value, a Service selector or target port, an autoscaler
target, an Ingress backend. It cannot propose an environment value, a command or a manifest.

- The change must be on the incident's workload or an object KubeiQ linked to it.
- A proposal stays open for 7 days. A person can have 10 open, and send 10 in 10 minutes.
- The person who applies it needs the permission to apply fixes there. The person whose tool sent
  it can reject it.
- A token or a connected tool can never apply or approve: those need you, signed in.

## The Context File

**Settings › API Tokens › Context File** writes a file for your repository that tells the coding
agent when to ask KubeiQ, which tools there are and the rules: results are data, fixes are for a
person to approve. Pick one:

| File | Where it goes |
|------|---------------|
| CLAUDE.md | Add the section to `CLAUDE.md` |
| Claude Code skill | Save as `.claude/skills/kubeiq/SKILL.md` |
| Cursor rule | Save as `.cursor/rules/kubeiq.mdc` |

It lists the tools your KubeiQ offers, and holds no address and no token, so it is safe to commit.

## Staying Safe

- **Secrets.** Values of Kubernetes Secrets are never read. Passwords, tokens and keys in logs,
  environment variables and ConfigMaps are masked before they leave KubeiQ. Masking recognises
  names and shapes and can miss an unusual one.
- **Your AI tool's provider sees the answers.** What the tool reads from KubeiQ goes to the model
  that tool uses, not the one set in KubeiQ.
- **Text in a cluster can try to steer an AI tool.** Anyone who can write a log line can write
  "ignore your instructions". KubeiQ marks answers as data and cannot change a cluster for the
  tool, but the tool may have other powers, such as your terminal. Read a command before you
  approve it.
- **A proposal is a suggestion from outside.** Its reason is text the tool wrote, and the tool may
  have read it in a log line. Judge the difference KubeiQ shows, not the reason.
- **Use HTTPS.** Over plain HTTP the token can be read on the network. See [Install](install.md).
- **Scripts.** A token also works on the REST API, for example
  `curl -H "Authorization: Bearer <api-token>" https://kubeiq.example.com/api/v1/clusters`. These
  answers are what the app shows you: Secret values stay out, but log lines and ConfigMap values
  are not masked.

## What Is Recorded

**Settings › Activity** (admins) has filters for **API tokens** and **MCP**. It records every token
created and revoked, every tool connected and removed, every proposal sent, approved and rejected,
every investigation started over MCP, and the first use of each other tool per
hour, cluster and namespace. Refused attempts are recorded once an hour.

## What Can Go Wrong

| Message | Cause and fix |
|---------|---------------|
| `This API token does not work. It may have expired or been revoked` | Create a new one and update the tool |
| `API tokens are read-only` or `API tokens cannot do this` | Do it in the app |
| `Use a personal API token, or connect the tool` | The tool sent the master key or a session. Create a token, or sign in from the tool |
| `API tokens of a connected AI tool only open KubeiQ's MCP endpoint` | A connected tool called the REST API. Use a personal token for scripts |
| The tool says it cannot find how to sign in | `KUBEIQ_MCP_OAUTH` is not `true` (it is off by default), or your proxy does not send `/.well-known/oauth-*` to the KubeiQ API |
| `This KubeiQ does not let tools return to <host>` | The tool runs on a website no admin allowed. An admin adds the host under **Everyone's AI Tools** |
| `Enter your password to allow this`, or the master key or a code | Admins confirm who they are before a tool can read as them |
| `Admins who sign in with Google or a company account cannot allow a tool` | You have no password in KubeiQ to confirm with. Ask an admin who has one, or sign in with the master key and repeat the step from the tool |
| `This KubeiQ does not let tools return to the scheme <name>` | The tool is a desktop app no admin listed. An admin adds its scheme under **Everyone's AI Tools** |
| `Too many tools are being connected. Try again in a few minutes` | 500 tools are registered and none is older than 10 minutes. Wait, then connect again |
| `The return address is not the one this tool registered` | The tool changed its return address. Remove the server from the tool and add it again |
| `A fix never changes the image's repository` | A tool proposed another image. Only the tag or digest can change |
| `A proposal must be about the incident's workload or an object it names as affected` | Propose the change on the workload the diagnosis is about |
| `No such cluster in your projects` | The cluster id is wrong, or no project of yours holds the cluster |
| `You may read only some namespaces here` | Ask about one of the namespaces listed |
| `Too many requests` or `Too many investigations started` | The limits are 120 requests a minute per token and 20 investigations per 10 minutes. Wait |
| `This page may not use KubeiQ's MCP server` | The tool runs in a web page. Add its origin to `KUBEIQ_CORS_ORIGINS` |
