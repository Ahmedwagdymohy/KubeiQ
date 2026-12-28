"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";

import { useConfirm } from "@/components/dialog";
import { Choice, dangerAction, Field, input, primaryButton, QueryState, Section } from "@/components/settings/fields";
import { SecretOnce } from "@/components/settings/secret-once";
import { useToast } from "@/components/toast";
import { CodeBlock, Terminal, TimeAgo } from "@/components/ui";
import { useProducts } from "@/hooks/use-products";
import { api, apiOrigin, type ApiToken } from "@/lib/api";

const KEY = ["me", "tokens"];
const EXPIRY: [number | null, string][] = [
  [30, "30 days"],
  [90, "90 days"],
  [365, "1 year"],
  [null, "Never"],
];

/** Settings › API Tokens: a user's own read-only keys, and how to connect an AI tool with one. */
export function TokensSection() {
  const tokens = useQuery({ queryKey: KEY, queryFn: api.apiTokens });
  const { has } = useProducts();
  const [created, setCreated] = useState<ApiToken | null>(null);
  return (
    <>
      <Section
        id="tokens"
        title="API Tokens"
        description="Keys for your scripts and AI tools. A token sees what you see and only reads: it cannot change a cluster, a setting or a user"
      >
        <div className="flex flex-col gap-6">
          <QueryState query={tokens} rows={3} title="Your tokens did not load" />
          {tokens.data && tokens.data.length > 0 && (
            <ul className="flex flex-col divide-y divide-border rounded-lg border border-border bg-bg">
              {tokens.data.map((token) => (
                <TokenRow
                  key={token.id}
                  token={token}
                  onRevoked={() => setCreated((c) => (c?.id === token.id ? null : c))}
                />
              ))}
            </ul>
          )}
          {created?.token && (
            <SecretOnce label={`Copy ${created.name} now, or use a setup below.`} value={created.token} noun="token" />
          )}
          {tokens.data && <CreateToken onCreated={setCreated} />}
        </div>
      </Section>
      <Section
        id="mcp"
        title="Connect an AI Tool"
        description={`KubeiQ is an MCP server. Your AI tool can ${has("doctor") ? "investigate, " : ""}read incidents${has("manager") ? ", logs and objects" : " and logs"} through it, within your access and with secrets masked`}
      >
        <ConnectTool token={created?.token} />
      </Section>
    </>
  );
}

function TokenRow({ token, onRevoked }: { token: ApiToken; onRevoked: () => void }) {
  const queryClient = useQueryClient();
  const confirm = useConfirm();
  const toast = useToast();
  const revoke = useMutation({
    mutationFn: () => api.revokeApiToken(token.id),
    onSuccess: () => {
      onRevoked();
      toast("Token revoked");
    },
    onError: (error) => toast.error(error.message),
    onSettled: () => queryClient.invalidateQueries({ queryKey: KEY }),
  });
  return (
    <li className="flex items-center gap-4 px-4 py-3">
      <div className="min-w-0 flex-1">
        <p className="flex flex-wrap items-baseline gap-x-3">
          <span className="truncate text-sm font-medium">{token.name}</span>
          <code className="font-mono text-xs text-subtle">{token.hint}</code>
        </p>
        <p className="mt-0.5 flex flex-wrap gap-x-3 text-[13px] text-subtle">
          <span className={token.expired ? "font-medium text-warning" : ""}>{expiry(token)}</span>
          <span>{token.last_used_at ? <>Last used <TimeAgo value={token.last_used_at} /></> : "Not used yet"}</span>
        </p>
      </div>
      <button
        type="button"
        className={dangerAction}
        aria-label={`Revoke ${token.name}`}
        disabled={revoke.isPending}
        onClick={async () => {
          if (
            await confirm({
              title: `Revoke ${token.name}?`,
              text: "Anything using this token stops working right away.",
              action: "Revoke",
            })
          )
            revoke.mutate();
        }}
      >
        Revoke
      </button>
    </li>
  );
}

function expiry(token: ApiToken): string {
  if (!token.expires_at) return "Never expires";
  const day = new Date(token.expires_at).toLocaleDateString(undefined, { month: "short", day: "numeric", year: "numeric" });
  return token.expired ? `Expired ${day}` : `Expires ${day}`;
}

function CreateToken({ onCreated }: { onCreated: (token: ApiToken) => void }) {
  const queryClient = useQueryClient();
  const [name, setName] = useState("");
  const [days, setDays] = useState<number | null>(90);
  const create = useMutation({
    mutationFn: () => api.createApiToken(name.trim(), days),
    onSuccess: (token) => {
      setName("");
      onCreated(token);
      queryClient.invalidateQueries({ queryKey: KEY });
    },
  });
  const submit = (event: FormEvent) => {
    event.preventDefault();
    create.mutate();
  };
  return (
    <form onSubmit={submit} className="flex flex-col gap-4">
      <div className="max-w-md">
        <Field label="Name" hint="Where you will use it, so you know which one to revoke">
          <input
            className={input}
            value={name}
            onChange={(e) => setName(e.target.value)}
            placeholder="Claude Code on my laptop"
            maxLength={64}
            pattern="[A-Za-z0-9][A-Za-z0-9 ._\-]*"
            title="Letters, digits, spaces, dots, dashes and underscores"
            required
          />
        </Field>
      </div>
      <div className="flex flex-col gap-2">
        <span id="token-expiry" className="text-sm font-medium">
          Expires after
        </span>
        <div role="radiogroup" aria-labelledby="token-expiry" className="flex flex-wrap gap-2">
          {EXPIRY.map(([value, label]) => (
            <Choice key={label} selected={days === value} onSelect={() => setDays(value)}>
              {label}
            </Choice>
          ))}
        </div>
        {days === null && (
          <p className="text-[13px] text-warning">A token that never expires works until you revoke it.</p>
        )}
      </div>
      {create.error && <p className="text-sm text-danger">{create.error.message}</p>}
      <div>
        <button type="submit" className={primaryButton} disabled={create.isPending}>
          {create.isPending ? "Creating" : "Create Token"}
        </button>
      </div>
    </form>
  );
}

const TOOLS = ["Claude Code", "Cursor", "Other"] as const;

function ConnectTool({ token }: { token?: string }) {
  const [tool, setTool] = useState<(typeof TOOLS)[number]>("Claude Code");
  const origin = apiOrigin();
  const url = `${origin}/api/v1/mcp`;
  const value = token ?? "<api-token>";
  const server = { url, headers: { Authorization: `Bearer ${value}` } };
  const config = (entry: object) => JSON.stringify({ mcpServers: { kubeiq: entry } }, null, 2);
  const open = origin.startsWith("http://") && !/^http:\/\/(localhost|127\.0\.0\.1|\[::1\])(:|$)/.test(origin);

  return (
    <div className="flex flex-col gap-4">
      <div role="radiogroup" aria-label="AI tool" className="flex flex-wrap gap-2">
        {TOOLS.map((name) => (
          <Choice key={name} selected={tool === name} onSelect={() => setTool(name)}>
            {name}
          </Choice>
        ))}
      </div>
      {tool === "Claude Code" && (
        <>
          <p className="text-sm text-muted">Run this once in a terminal, then check it with /mcp in Claude Code.</p>
          <Terminal
            commands={[`claude mcp add --scope user --transport http kubeiq ${url} --header "Authorization: Bearer ${value}"`]}
          />
        </>
      )}
      {tool === "Cursor" && (
        <>
          <p className="text-sm text-muted">
            Add this to <code className="font-mono text-xs">~/.cursor/mcp.json</code>.
          </p>
          <CodeBlock text={config(server)} />
        </>
      )}
      {tool === "Other" && (
        <>
          <p className="text-sm text-muted">
            Any tool that supports MCP over HTTP needs the address and one header. Many read this form:
          </p>
          <CodeBlock text={config({ type: "http", ...server })} />
        </>
      )}
      <p className="text-[13px] text-subtle">
        {token
          ? "Your new token is filled in. Keep it out of files you commit or share."
          : "Create a token above and it is filled in here, or replace <api-token> with one you saved."}
      </p>
      {open && (
        <p className="text-[13px] text-warning">
          This address is not encrypted, so the token can be read on the network. Give KubeiQ a domain to serve it over HTTPS.
        </p>
      )}
    </div>
  );
}
