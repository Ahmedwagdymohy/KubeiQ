"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";

import { useConfirm } from "@/components/dialog";
import { dangerAction, Field, input, primaryButton, QueryState, secondaryButton, Section, textAction, Switch } from "@/components/settings/fields";
import { useToast } from "@/components/toast";
import { TimeAgo } from "@/components/ui";
import { mcpSources, type McpSource, type McpSourceTool } from "@/lib/mcp-sources";
import { upsert } from "@/lib/upsert";

const KEY = ["settings", "mcp-sources"];

/**
 * Settings › MCP Sources: MCP servers of other systems (monitoring, tickets, documents) whose
 * read-only tools the AI may call during an investigation. Nothing is callable until it is
 * ticked here, and a tool that changes on its server loses its tick (ADR 0055).
 */
export function McpSourcesSection() {
  const sources = useQuery({ queryKey: KEY, queryFn: mcpSources.list });
  // The server in the form: one being edited, "new" for an empty form, or none.
  const [editing, setEditing] = useState<McpSource | "new" | null>(null);
  const open = editing ?? (sources.data?.length === 0 ? "new" : null);
  return (
    <Section
      id="mcp-sources"
      title="MCP Sources"
      preview="with the MCP servers of real products"
      description="Let investigations read from your other systems, such as monitoring or tickets, through their MCP servers. The AI can call only the tools you allow here, and only tools that read. A tool you allow receives data about your clusters: what the AI sends when it calls it"
    >
      <div className="flex flex-col gap-6">
        <QueryState query={sources} rows={2} title="The MCP servers did not load" />
        {sources.data?.map((source) => (
          <SourceCard key={source.id} source={source} onEdit={() => setEditing(source)} onRemoved={() => setEditing((e) => (e !== "new" && e?.id === source.id ? null : e))} />
        ))}
        {sources.data && open === null && (
          <div>
            <button type="button" className={secondaryButton} onClick={() => setEditing("new")}>
              Add Server
            </button>
          </div>
        )}
        {sources.data && open !== null && (
          <SourceForm
            key={open === "new" ? "new" : open.id}
            source={open === "new" ? null : open}
            canCancel={sources.data.length > 0}
            onDone={() => setEditing(null)}
          />
        )}
      </div>
    </Section>
  );
}

function SourceCard({ source, onEdit, onRemoved }: { source: McpSource; onEdit: () => void; onRemoved: () => void }) {
  const queryClient = useQueryClient();
  const confirm = useConfirm();
  const toast = useToast();
  const settle = () => queryClient.invalidateQueries({ queryKey: KEY });
  const remove = useMutation({
    mutationFn: () => mcpSources.remove(source.id),
    onSuccess: () => {
      onRemoved();
      toast("MCP server removed");
    },
    onError: (error) => toast.error(error.message),
    onSettled: settle,
  });
  const refresh = useMutation({
    mutationFn: () => mcpSources.refresh(source.id),
    onSuccess: () => toast("Tool list updated"),
    onError: (error) => toast.error(error.message),
    onSettled: settle,
  });
  const allowed = source.tools.filter((t) => t.allowed).length;
  return (
    <div className="flex flex-col rounded-lg border border-border bg-bg">
      <div className="flex flex-wrap items-center gap-x-4 gap-y-2 px-4 py-3">
        <div className="min-w-0 flex-1">
          <p className="truncate text-sm font-medium">
            {source.name}
            {!source.enabled && <span className="ml-2 font-normal text-subtle">Turned off</span>}
          </p>
          <p className="mt-0.5 flex flex-wrap gap-x-3 text-[13px] text-subtle">
            <span className="truncate font-mono text-xs">{source.url}</span>
            <span>{source.header_names.length ? `Sends ${source.header_names.join(", ")}` : "No sign-in header"}</span>
            <span>{source.argument_mode === "text" ? "Receives any text from your clusters" : "Receives names and times only"}</span>
            {source.checked_at && (
              <span>
                Checked <TimeAgo value={source.checked_at} />
              </span>
            )}
          </p>
        </div>
        <button type="button" className={textAction} disabled={refresh.isPending} onClick={() => refresh.mutate()}>
          {refresh.isPending ? "Checking" : "Check Again"}
        </button>
        <button type="button" className={textAction} aria-label={`Edit ${source.name}`} onClick={onEdit}>
          Edit
        </button>
        <button
          type="button"
          className={dangerAction}
          aria-label={`Remove ${source.name}`}
          disabled={remove.isPending}
          onClick={async () => {
            if (await confirm({ title: `Remove ${source.name}?`, text: "Investigations stop reading from it. Its saved headers are deleted", action: "Remove" }))
              remove.mutate();
          }}
        >
          Remove
        </button>
      </div>
      {source.problem && (
        <p role="alert" className="border-t border-border px-4 py-3 text-sm text-danger">
          {source.problem}
        </p>
      )}
      {source.tools.length > 0 && <Tools key={source.tools.map((t) => `${t.seen}${t.allowed}`).join()} source={source} allowedCount={allowed} />}
      {source.tools.length === 0 && !source.problem && <p className="border-t border-border px-4 py-3 text-sm text-muted">This server offers no tools.</p>}
    </div>
  );
}

function Tools({ source, allowedCount }: { source: McpSource; allowedCount: number }) {
  const queryClient = useQueryClient();
  const toast = useToast();
  const [ticked, setTicked] = useState(() => new Set(source.tools.filter((t) => t.allowed).map((t) => t.name)));
  const dirty = ticked.size !== allowedCount || source.tools.some((t) => t.allowed !== ticked.has(t.name));
  const save = useMutation({
    mutationFn: () => mcpSources.allow(source.id, Object.fromEntries(source.tools.filter((t) => ticked.has(t.name)).map((t) => [t.name, t.seen]))),
    onSuccess: (saved) => {
      const count = saved.tools.filter((t) => t.allowed).length;
      toast(count ? `The AI may call ${count} tool${count === 1 ? "" : "s"} of ${saved.name}` : `The AI may call no tool of ${saved.name}`);
    },
    onError: (error) => toast.error(error.message),
    onSettled: () => queryClient.invalidateQueries({ queryKey: KEY }),
  });
  const toggle = (name: string) =>
    setTicked((old) => {
      const next = new Set(old);
      if (!next.delete(name)) next.add(name);
      return next;
    });
  return (
    <div className="flex flex-col border-t border-border">
      <p className="border-b border-border px-4 py-3 text-[13px] text-muted">
        {source.argument_mode === "text"
          ? `Each tool you tick is sent data from your clusters when the AI calls it, and ${source.name} may keep it. That can be any text an investigation read: log lines, messages, names. Secrets are masked first.`
          : `Each tool you tick is sent data from your clusters when the AI calls it, and ${source.name} may keep it: the names of workloads, namespaces and kinds, and times. A call that holds a log line or a sentence is not made. Single words can still pass.`}
      </p>
      <ul className="flex flex-col divide-y divide-border">
        {source.tools.map((tool) => (
          <ToolRow key={tool.name} tool={tool} ticked={ticked.has(tool.name)} onToggle={() => toggle(tool.name)} />
        ))}
      </ul>
      <div className="flex flex-wrap items-center gap-x-4 gap-y-2 border-t border-border px-4 py-3">
        <button type="button" className={secondaryButton} disabled={!dirty || save.isPending} onClick={() => save.mutate()}>
          {save.isPending ? "Saving" : "Save Allowed Tools"}
        </button>
        <span className="text-[13px] text-subtle">
          {allowedCount ? `${allowedCount} of ${source.tools.length} allowed` : "None allowed yet, so investigations do not use this server"}
        </span>
      </div>
    </div>
  );
}

function ToolRow({ tool, ticked, onToggle }: { tool: McpSourceTool; ticked: boolean; onToggle: () => void }) {
  const id = `mcp-tool-${tool.seen.slice(0, 12)}`;
  return (
    <li className="flex items-start gap-3 px-4 py-3">
      <input id={id} type="checkbox" className="mt-1 h-4 w-4 shrink-0 accent-[var(--accent)]" checked={ticked} disabled={!tool.read_only} onChange={onToggle} />
      <label htmlFor={id} className="flex min-w-0 flex-1 flex-col gap-0.5">
        <span className="flex flex-wrap items-baseline gap-x-2">
          <span className="font-mono text-[13px] font-medium">{tool.name}</span>
          {!tool.read_only && <span className="text-[13px] text-warning">May change things, so it cannot be allowed</span>}
          {tool.changed && tool.read_only && <span className="text-[13px] text-warning">Changed on the server. Review it and allow it again</span>}
        </span>
        <span className="break-words text-sm text-muted">{tool.description || "The server gives no description"}</span>
        {tool.arguments.length > 0 && <span className="break-words text-[13px] text-subtle">Takes {tool.arguments.join(", ")}</span>}
      </label>
    </li>
  );
}

function SourceForm({ source, canCancel, onDone }: { source: McpSource | null; canCancel: boolean; onDone: () => void }) {
  const queryClient = useQueryClient();
  const toast = useToast();
  const [name, setName] = useState(source?.name ?? "");
  const [url, setUrl] = useState(source?.url ?? "");
  const [header, setHeader] = useState(source?.header_names[0] ?? "Authorization");
  const [value, setValue] = useState("");
  const [enabled, setEnabled] = useState(source?.enabled ?? true);
  const [anyText, setAnyText] = useState(source?.argument_mode === "text");
  const saved = source !== null && source.header_names.length > 0;
  const keeps = saved && value === "" && header === source.header_names[0];
  const body = () => ({
    name,
    url: url.trim(),
    enabled,
    argument_mode: anyText ? ("text" as const) : ("identifiers" as const),
    // Nothing typed: keep what is saved (or none, for a new server).
    headers: value ? { [header.trim() || "Authorization"]: value } : keeps ? undefined : source ? {} : undefined,
  });
  const save = useMutation({
    mutationFn: () => (source ? mcpSources.edit(source.id, body()) : mcpSources.add(body())),
    onSuccess: (made) => {
      toast(made.problem ? `Saved ${made.name}, but it did not answer` : source ? `Saved ${made.name}` : `Added ${made.name}. Allow the tools the AI may call`);
      // The saved one is in the list before the form closes.
      queryClient.setQueryData<McpSource[]>(KEY, (now) => upsert(now, made, (s) => s.id === made.id));
      queryClient.invalidateQueries({ queryKey: KEY });
      onDone();
    },
  });
  const submit = (event: FormEvent) => {
    event.preventDefault();
    save.mutate();
  };
  return (
    <form onSubmit={submit} className="flex max-w-md flex-col gap-4" autoComplete="off">
      <h2 className="font-semibold">{source ? `Edit ${source.name}` : "Add an MCP Server"}</h2>
      <Field label="Name" hint="The AI and the activity log call it by this name">
        <input className={input} value={name} onChange={(e) => setName(e.target.value)} placeholder="Grafana" required maxLength={60} spellCheck={false} />
      </Field>
      <Field label="Address" hint="An MCP server over HTTP. KubeiQ does not start programs, so servers that run as a command are not supported">
        <input className={input} type="url" value={url} onChange={(e) => setUrl(e.target.value)} placeholder="https://grafana.example.com/mcp" required maxLength={2048} spellCheck={false} />
      </Field>
      <Field label="Sign-In Header" hint="Optional. The name of the header the server expects">
        <input className={input} value={header} onChange={(e) => setHeader(e.target.value)} placeholder="Authorization" maxLength={64} spellCheck={false} />
      </Field>
      <Field
        label="Header Value"
        hint={
          keeps
            ? "Saved. Leave it empty to keep it. A new address needs it again"
            : "For example Bearer and a token that can only read. Stored encrypted, never shown again, and sent to this address only"
        }
      >
        <input type="password" className={input} value={value} onChange={(e) => setValue(e.target.value)} placeholder="Bearer ..." autoComplete="new-password" maxLength={4096} />
      </Field>
      <div className="flex flex-col gap-1">
        <Switch checked={anyText} onChange={setAnyText} label="The AI may send any text to this server" />
        <p className="text-[13px] text-subtle">
          Off: its tools get names of workloads, namespaces and kinds, times and numbers only. On: also log lines and other text read in your clusters, for tools that take a query or a question.
        </p>
      </div>
      {source && <Switch checked={enabled} onChange={setEnabled} label="Investigations may use this server" />}
      {save.error && (
        <p role="alert" className="text-sm text-danger">
          {save.error.message}
        </p>
      )}
      <div className="flex gap-2">
        <button type="submit" className={primaryButton} disabled={save.isPending}>
          {save.isPending ? "Connecting" : source ? "Save Server" : "Add Server"}
        </button>
        {canCancel && (
          <button type="button" className={secondaryButton} onClick={onDone}>
            Cancel
          </button>
        )}
      </div>
    </form>
  );
}
