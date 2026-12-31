"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";

import { useConfirm } from "@/components/dialog";
import { Choice, dangerAction, QueryState, secondaryButton } from "@/components/settings/fields";
import { useToast } from "@/components/toast";
import { CodeBlock, Terminal, TimeAgo } from "@/components/ui";
import { apiOrigin } from "@/lib/api";
import { mcp, type Connection, type ContextKind } from "@/lib/mcp";

const TOOLS = ["Claude Code", "Cursor", "Other"] as const;
const WAYS = ["Sign in from the tool", "API token"] as const;
const CONNECTIONS = ["me", "connections"];

/** How to connect an AI tool: by signing in from the tool (OAuth), or with a personal token. */
export function ConnectTool({ token }: { token?: string }) {
  const [tool, setTool] = useState<(typeof TOOLS)[number]>("Claude Code");
  const [way, setWay] = useState<(typeof WAYS)[number]>(token ? "API token" : "Sign in from the tool");
  const origin = apiOrigin();
  const url = `${origin}/api/v1/mcp`;
  const byToken = way === "API token" || Boolean(token);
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

function ConnectionRow({ connection }: { connection: Connection }) {
  const queryClient = useQueryClient();
  const confirm = useConfirm();
  const toast = useToast();
  const remove = useMutation({
    mutationFn: () => mcp.removeConnection(connection.id),
    onSuccess: () => toast("Tool removed"),
    onError: (error) => toast.error(error.message),
    onSettled: () => queryClient.invalidateQueries({ queryKey: CONNECTIONS }),
  });
  const until = new Date(connection.expires_at).toLocaleDateString(undefined, { month: "short", day: "numeric", year: "numeric" });
  return (
    <li className="flex items-center gap-4 px-4 py-3">
      <div className="min-w-0 flex-1">
        <p className="truncate text-sm font-medium">{connection.client_name}</p>
        <p className="mt-0.5 flex flex-wrap gap-x-3 text-[13px] text-subtle">
          <span>
            Connected <TimeAgo value={connection.created_at} />
          </span>
          <span>{connection.last_used_at ? <>Last used <TimeAgo value={connection.last_used_at} /></> : "Not used yet"}</span>
          <span>Asks again {until}</span>
        </p>
      </div>
      <button
        type="button"
        className={dangerAction}
        aria-label={`Remove ${connection.client_name}`}
        disabled={remove.isPending}
        onClick={async () => {
          if (
            await confirm({
              title: `Remove ${connection.client_name}?`,
              text: "It stops working right away. To use it again you allow it again from the tool.",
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
