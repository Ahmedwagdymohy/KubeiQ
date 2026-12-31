"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";

import { useConfirm } from "@/components/dialog";
import { Choice, dangerAction, Field, input, QueryState, secondaryButton } from "@/components/settings/fields";
import { useToast } from "@/components/toast";
import { CodeBlock, Terminal, TimeAgo } from "@/components/ui";
import { apiOrigin } from "@/lib/api";
import { mcp, type ConnectedTools as Everyone, type Connection, type ContextKind } from "@/lib/mcp";

const TOOLS = ["Claude Code", "Cursor", "Other"] as const;
const WAYS = ["Sign in from the tool", "API token"] as const;
const CONNECTIONS = ["me", "connections"];
const EVERYONE = ["settings", "connected-tools"];
const SIGN_IN = ["oauth", "on"];

/** How to connect an AI tool: by signing in from the tool (OAuth), or with a personal token. */
export function ConnectTool({ token }: { token?: string }) {
  const [tool, setTool] = useState<(typeof TOOLS)[number]>("Claude Code");
  const [way, setWay] = useState<(typeof WAYS)[number]>(token ? "API token" : "Sign in from the tool");
  const signIn = useQuery({ queryKey: SIGN_IN, queryFn: mcp.signInOn, staleTime: 60_000 });
  const off = signIn.data === false;
  const origin = apiOrigin();
  const url = `${origin}/api/v1/mcp`;
  const byToken = way === "API token" || Boolean(token) || off;
  const value = token ?? "<api-token>";
  const server = byToken ? { url, headers: { Authorization: `Bearer ${value}` } } : { url };
  const config = (entry: object) => JSON.stringify({ mcpServers: { kubeiq: entry } }, null, 2);
  const open = origin.startsWith("http://") && !/^http:\/\/(localhost|127\.0\.0\.1|\[::1\])(:|$)/.test(origin);

  return (
    <div className="flex flex-col gap-4">
      <div className="flex flex-wrap gap-x-8 gap-y-3">
        <div role="radiogroup" aria-label="AI tool" className="flex flex-wrap gap-2">
          {TOOLS.map((name) => (
            <Choice key={name} selected={tool === name} onSelect={() => setTool(name)}>
              {name}
            </Choice>
          ))}
        </div>
        <div role="radiogroup" aria-label="How the tool signs in" className="flex flex-wrap gap-2">
          {WAYS.map((name) => (
            <Choice key={name} selected={(byToken ? "API token" : "Sign in from the tool") === name} onSelect={() => setWay(name)}>
              {name}
            </Choice>
          ))}
        </div>
      </div>
      {tool === "Claude Code" && (
        <>
          <p className="text-sm text-muted">
            {byToken
              ? "Run this once in a terminal, then check it with /mcp in Claude Code."
              : "Run this once in a terminal. Then type /mcp in Claude Code, pick kubeiq and choose to authenticate: your browser opens KubeiQ and asks you to allow it."}
          </p>
          <Terminal
            commands={[
              byToken
                ? `claude mcp add --scope user --transport http kubeiq ${url} --header "Authorization: Bearer ${value}"`
                : `claude mcp add --scope user --transport http kubeiq ${url}`,
            ]}
          />
        </>
      )}
      {tool === "Cursor" && (
        <>
          <p className="text-sm text-muted">
            Add this to <code className="font-mono text-xs">~/.cursor/mcp.json</code>.
            {!byToken && " Cursor then asks you to sign in to KubeiQ in your browser."}
          </p>
          <CodeBlock text={config(server)} />
        </>
      )}
      {tool === "Other" && (
        <>
          <p className="text-sm text-muted">
            {byToken
              ? "Any tool that supports MCP over HTTP needs the address and one header. Many read this form:"
              : "A tool that supports MCP sign-in (OAuth) needs only the address. Many read this form:"}
          </p>
          <CodeBlock text={config({ type: "http", ...server })} />
        </>
      )}
      {off && (
        <p className="text-[13px] text-subtle">
          Signing in from the tool is off on this KubeiQ, so a tool connects with an API token. An admin can turn it on.
        </p>
      )}
      <p className="text-[13px] text-subtle">
        {!byToken
          ? "No token to copy or store. The tool is listed under Connected tools, where you can remove it."
          : token
            ? "Your new token is filled in. Keep it out of files you commit or share."
            : "Create a token above and it is filled in here, or replace <api-token> with one you saved."}
      </p>
      {open && (
        <p className="text-[13px] text-warning">
          This address is not encrypted, so what the tool sends can be read on the network. Give KubeiQ a domain to serve it over HTTPS.
        </p>
      )}
    </div>
  );
}

/** The AI tools this person connected by signing in. Each can be removed on its own. */
export function ConnectedTools() {
  const connections = useQuery({ queryKey: CONNECTIONS, queryFn: mcp.connections });
  if (!connections.data) return <QueryState query={connections} rows={2} title="Your connected tools did not load" />;
  if (connections.data.length === 0)
    return <p className="text-sm text-muted">No tool is connected this way yet. A tool appears here after you allow it in your browser.</p>;
  return (
    <ul className="flex flex-col divide-y divide-border rounded-lg border border-border bg-bg">
      {connections.data.map((connection) => (
        <ConnectionRow key={connection.id} connection={connection} />
      ))}
    </ul>
  );
}

/**
 * For admins: every person's connected tools, and the websites and desktop apps a tool may return
 * to. A tool that returns to localhost needs no entry; a web tool does, because its name proves
 * nothing, and a desktop app must be one of the named ones.
 */
export function EveryonesTools() {
  const tools = useQuery({ queryKey: EVERYONE, queryFn: mcp.everyonesTools });
  if (!tools.data) return <QueryState query={tools} rows={3} title="The connected tools did not load" />;
  const { enabled, connections } = tools.data;
  return (
    <div className="flex flex-col gap-8">
      {!enabled && (
        <p className="text-sm text-muted">
          Signing in from a tool is off, so nobody can connect one this way and tools connected earlier do not work. People connect
          tools with API tokens. To turn it on, set <code className="font-mono text-xs">KUBEIQ_MCP_OAUTH=true</code> and restart KubeiQ.
        </p>
      )}
      <AllowedHosts tools={tools.data} />
      <AllowedApps tools={tools.data} />
      <div className="flex flex-col gap-3">
        <h3 className="text-sm font-semibold">Connected by People</h3>
        {connections.length === 0 ? (
          <p className="text-sm text-muted">Nobody has connected a tool by signing in from it.</p>
        ) : (
          <ul className="flex flex-col divide-y divide-border rounded-lg border border-border bg-bg">
            {connections.map((connection) => (
              <ConnectionRow key={connection.id} connection={connection} owner={connection.username} />
            ))}
          </ul>
        )}
      </div>
    </div>
  );
}

function AllowedHosts({ tools }: { tools: Everyone }) {
  const queryClient = useQueryClient();
  const toast = useToast();
  const [host, setHost] = useState("");
  const save = useMutation({
    mutationFn: mcp.saveHosts,
    onSuccess: (saved) => {
      queryClient.setQueryData(EVERYONE, saved);
      setHost("");
      toast("Saved");
    },
  });
  const add = (event: FormEvent) => {
    event.preventDefault();
    if (host.trim()) save.mutate([...tools.hosts, host.trim()]);
  };
  return (
    <div className="flex flex-col gap-3">
      <div className="flex flex-col gap-1">
        <h3 className="text-sm font-semibold">Websites Tools May Return To</h3>
        <p className="text-[13px] text-subtle">
          A tool that returns to the person&apos;s own computer always may. A web tool sends the person to its website with the access, so allow only
          sites you trust. Anyone can give a tool any name
        </p>
      </div>
      {tools.hosts.length > 0 && (
        <ul className="flex flex-col divide-y divide-border rounded-lg border border-border bg-bg">
          {tools.hosts.map((name) => (
            <li key={name} className="flex items-center gap-4 px-4 py-2.5">
              <code className="min-w-0 flex-1 truncate font-mono text-xs">{name}</code>
              <button
                type="button"
                className={dangerAction}
                aria-label={`Remove ${name}`}
                disabled={save.isPending}
                onClick={() => save.mutate(tools.hosts.filter((other) => other !== name))}
              >
                Remove
              </button>
            </li>
          ))}
        </ul>
      )}
      <form onSubmit={add} className="flex flex-wrap items-end gap-3">
        <div className="min-w-0 max-w-xs flex-1">
          <Field label="Add a website">
            <input className={input} value={host} onChange={(e) => setHost(e.target.value)} placeholder="claude.ai" maxLength={253} />
          </Field>
        </div>
        <button type="submit" className={secondaryButton} disabled={save.isPending || !host.trim()}>
          Add
        </button>
      </form>
      {save.error && <p className="text-sm text-danger">{save.error.message}</p>}
    </div>
  );
}

function AllowedApps({ tools }: { tools: Everyone }) {
  const queryClient = useQueryClient();
  const toast = useToast();
  const [scheme, setScheme] = useState("");
  const save = useMutation({
    mutationFn: mcp.saveSchemes,
    onSuccess: (saved) => {
      queryClient.setQueryData(EVERYONE, saved);
      setScheme("");
      toast("Saved");
    },
  });
  const add = (event: FormEvent) => {
    event.preventDefault();
    if (scheme.trim()) save.mutate([...tools.schemes, scheme.trim()]);
  };
  return (
    <div className="flex flex-col gap-3">
      <div className="flex flex-col gap-1">
        <h3 className="text-sm font-semibold">Desktop Apps Tools May Return To</h3>
        <p className="text-[13px] text-subtle">
          A desktop tool is opened through a link of its own, such as <span className="font-mono text-xs">cursor://</span>. Only the
          apps listed here may be opened with the access. A tool that returns to an address on the person&apos;s computer needs no
          entry
        </p>
      </div>
      {tools.schemes.length > 0 && (
        <ul className="flex flex-col divide-y divide-border rounded-lg border border-border bg-bg">
          {tools.schemes.map((name) => (
            <li key={name} className="flex items-center gap-4 px-4 py-2.5">
              <code className="min-w-0 flex-1 truncate font-mono text-xs">{name}</code>
              <button
                type="button"
                className={dangerAction}
                aria-label={`Remove ${name}`}
                disabled={save.isPending}
                onClick={() => save.mutate(tools.schemes.filter((other) => other !== name))}
              >
                Remove
              </button>
            </li>
          ))}
        </ul>
      )}
      <form onSubmit={add} className="flex flex-wrap items-end gap-3">
        <div className="min-w-0 max-w-xs flex-1">
          <Field label="Add a desktop app">
            <input className={`${input} font-mono`} value={scheme} onChange={(e) => setScheme(e.target.value)} placeholder="cursor" maxLength={32} />
          </Field>
        </div>
        <button type="submit" className={secondaryButton} disabled={save.isPending || !scheme.trim()}>
          Add
        </button>
      </form>
      {save.error && <p className="text-sm text-danger">{save.error.message}</p>}
    </div>
  );
}

function ConnectionRow({ connection, owner }: { connection: Connection; owner?: string }) {
  const queryClient = useQueryClient();
  const confirm = useConfirm();
  const toast = useToast();
  const remove = useMutation({
    mutationFn: () => (owner ? mcp.removeAnyones(connection.id) : mcp.removeConnection(connection.id)),
    onSuccess: () => toast("Tool removed"),
    onError: (error) => toast.error(error.message),
    onSettled: () => {
      queryClient.invalidateQueries({ queryKey: CONNECTIONS });
      queryClient.invalidateQueries({ queryKey: EVERYONE });
    },
  });
  const until = new Date(connection.expires_at).toLocaleDateString(undefined, { month: "short", day: "numeric", year: "numeric" });
  return (
    <li className="flex items-center gap-4 px-4 py-3">
      <div className="min-w-0 flex-1">
        <p className="truncate text-sm font-medium">
          {connection.client_name}
          {owner && <span className="font-normal text-muted"> for {owner}</span>}
        </p>
        <p className="mt-0.5 flex flex-wrap gap-x-3 text-[13px] text-subtle">
          <span>
            Connected <TimeAgo value={connection.created_at} />
          </span>
          {connection.returns_to && <span>Returns to {connection.returns_to}</span>}
          <span>{connection.last_used_at ? <>Last used <TimeAgo value={connection.last_used_at} /></> : "Not used yet"}</span>
          <span>Asks again {until}</span>
        </p>
      </div>
      <button
        type="button"
        className={dangerAction}
        aria-label={owner ? `Remove ${connection.client_name} of ${owner}` : `Remove ${connection.client_name}`}
        disabled={remove.isPending}
        onClick={async () => {
          if (
            await confirm({
              title: owner ? `Remove ${connection.client_name} of ${owner}?` : `Remove ${connection.client_name}?`,
              text: owner
                ? `It stops working right away. ${owner} can allow it again from the tool. Recorded in Activity.`
                : "It stops working right away. To use it again you allow it again from the tool.",
              action: "Remove",
            })
          )
            remove.mutate();
        }}
      >
        Remove
      </button>
    </li>
  );
}

const FILES: [ContextKind, string][] = [
  ["claude", "CLAUDE.md"],
  ["claude-skill", "Claude Code skill"],
  ["cursor", "Cursor rule"],
];

/** A file for the repository that tells the coding agent when to use KubeiQ and the rules. */
export function ContextFiles() {
  const files = useQuery({ queryKey: ["mcp", "context"], queryFn: mcp.contextFiles, staleTime: Infinity });
  const [kind, setKind] = useState<ContextKind>("claude");
  const file = files.data?.find((f) => f.kind === kind);
  const download = () => {
    if (!file) return;
    const link = document.createElement("a");
    link.href = URL.createObjectURL(new Blob([file.content], { type: "text/markdown" }));
    link.download = file.path.split("/").pop() ?? "kubeiq.md";
    link.click();
    URL.revokeObjectURL(link.href);
  };
  return (
    <div className="flex flex-col gap-4">
      <div role="radiogroup" aria-label="Kind of file" className="flex flex-wrap gap-2">
        {FILES.map(([value, label]) => (
          <Choice key={value} selected={kind === value} onSelect={() => setKind(value)}>
            {label}
          </Choice>
        ))}
      </div>
      {!file && <QueryState query={files} rows={4} title="The file did not load" />}
      {file && (
        <>
          <p className="text-sm text-muted">
            {file.append ? "Add this to " : "Save this as "}
            <code className="font-mono text-xs">{file.path}</code> in your repository. It lists the tools this KubeiQ offers, and holds no address and no token.
          </p>
          <CodeBlock text={file.content} className="max-h-80 whitespace-pre-wrap break-words" />
          <div>
            <button type="button" className={secondaryButton} onClick={download}>
              Download
            </button>
          </div>
        </>
      )}
    </div>
  );
}
