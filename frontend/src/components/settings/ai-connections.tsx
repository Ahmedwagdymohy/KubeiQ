"use client";

import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";

import { useConfirm } from "@/components/dialog";
import { dangerAction, Field, input, primaryButton, secondaryButton, textAction } from "@/components/settings/fields";
import { useToast } from "@/components/toast";
import { api, type AIConnection, type AIConnectionInput, type AISettings, type Provider, type TestResult } from "@/lib/api";

const ENVIRONMENT = "environment";
const USAGE = ["settings", "ai-usage"];

function useSaved() {
  const queryClient = useQueryClient();
  return (data: AISettings) => {
    queryClient.setQueryData(["settings", "ai"], data);
    queryClient.invalidateQueries({ queryKey: ["ai-status"] });
  };
}

/** The saved connections as rows, each with its own test, and the form to add or edit one. */
export function AIConnections({ saved, providers }: { saved: AISettings; providers: Provider[] }) {
  const [open, setOpen] = useState<string | null>(null); // a connection's id, or "new"
  const none = saved.connections.length === 0;
  return (
    <div className="flex flex-col gap-4">
      <div className="flex items-center justify-between gap-3">
        <h2 className="text-sm font-medium">Connections</h2>
        {!none && open !== "new" && (
          <button type="button" className={secondaryButton} onClick={() => setOpen("new")}>
            Add Connection
          </button>
        )}
      </div>
      {!none && (
        <ul className="flex flex-col gap-2">
          {saved.connections.map((c) =>
            open === c.id ? (
              <li key={c.id}>
                <ConnectionForm connection={c} providers={providers} onClose={() => setOpen(null)} />
              </li>
            ) : (
              <ConnectionRow key={c.id} connection={c} isDefault={c.id === saved.default_id} providers={providers} onEdit={() => setOpen(c.id)} />
            ),
          )}
        </ul>
      )}
      {(none || open === "new") && <ConnectionForm providers={providers} onClose={none ? undefined : () => setOpen(null)} />}
    </div>
  );
}

function TestLine({ test }: { test: TestResult }) {
  return (
    <p role="status" className={`break-words text-[13px] ${test.ok ? "text-healthy" : "text-danger"}`}>
      {test.ok ? `Connected to ${test.model} in ${test.latency_ms} ms` : test.message}
    </p>
  );
}

const failed = (e: Error): TestResult => ({ ok: false, model: null, message: e.message, latency_ms: null });

function ConnectionRow({
  connection: c,
  isDefault,
  providers,
  onEdit,
}: {
  connection: AIConnection;
  isDefault: boolean;
  providers: Provider[];
  onEdit: () => void;
}) {
  const confirm = useConfirm();
  const toast = useToast();
  const onSaved = useSaved();
  const queryClient = useQueryClient();
  const [test, setTest] = useState<TestResult | null>(null);
  const run = useMutation({
    mutationFn: () => api.testAIConnection(c.id),
    onMutate: () => setTest(null),
    onSuccess: setTest,
    onError: (e: Error) => setTest(failed(e)),
    onSettled: () => queryClient.invalidateQueries({ queryKey: USAGE }), // a test costs tokens too
  });
  const remove = useMutation({
    mutationFn: () => api.removeAIConnection(c.id),
    onSuccess: (data) => {
      onSaved(data);
      toast(`${c.name} removed`);
    },
  });
  const server = c.id === ENVIRONMENT;
  const details = [
    server ? "Set on the server" : providers.find((p) => p.id === c.provider)?.label,
    c.api_base,
    c.api_key_set && (c.api_key_hint ? `Key •••• ${c.api_key_hint}` : "Key saved"),
    !c.price_known && "Price not known",
  ].filter(Boolean);

  return (
    <li className="flex flex-col gap-2 rounded-lg border border-border bg-bg px-4 py-3">
      <div className="flex flex-wrap items-start justify-between gap-x-4 gap-y-2">
        <div className="flex min-w-0 flex-col gap-0.5">
          <span className="flex flex-wrap items-center gap-2 text-sm">
            <span className="font-medium">{c.name}</span>
            {isDefault && <span className="rounded-full bg-surface-2 px-2 py-0.5 text-xs text-muted">Default</span>}
          </span>
          <code className="break-all font-mono text-[13px] text-muted">{c.model}</code>
          <span className="break-words text-[13px] text-subtle">{details.join(" · ")}</span>
        </div>
        <span className="flex items-center gap-4">
          <button type="button" className={textAction} disabled={run.isPending} aria-label={`Test ${c.name}`} onClick={() => run.mutate()}>
            {run.isPending ? "Testing" : "Test"}
          </button>
          {!server && (
            <>
              <button type="button" className={textAction} aria-label={`Edit ${c.name}`} onClick={onEdit}>
                Edit
              </button>
              <button
                type="button"
                className={dangerAction}
                disabled={remove.isPending}
                aria-label={`Remove ${c.name}`}
                onClick={async () => {
                  const text = "Its key is deleted. Work that used it goes to the default model.";
                  if (await confirm({ title: `Remove ${c.name}?`, text, action: "Remove" })) remove.mutate();
                }}
              >
                Remove
              </button>
            </>
          )}
        </span>
      </div>
      {c.problem && <p className="text-[13px] text-danger">{c.problem}</p>}
      {test && <TestLine test={test} />}
      {remove.error && (
        <p role="alert" className="text-[13px] text-danger">
          {remove.error.message}
        </p>
      )}
    </li>
  );
}

function ConnectionForm({ connection, providers, onClose }: { connection?: AIConnection; providers: Provider[]; onClose?: () => void }) {
  const toast = useToast();
  const onSaved = useSaved();
  const queryClient = useQueryClient();
  const [form, setForm] = useState({
    name: connection?.name ?? "",
    provider: connection?.provider ?? providers[0].id,
    model: connection?.model ?? "",
    api_base: connection?.api_base ?? "",
    api_version: connection?.api_version ?? "",
  });
  // undefined: keep the saved key; "": remove it; text: replace it.
  const [key, setKey] = useState<string | undefined>(undefined);
  const [test, setTest] = useState<TestResult | null>(null);
  const provider = providers.find((p) => p.id === form.provider) ?? providers[0];
  const set = (k: keyof typeof form, v: string) => {
    setForm((f) => ({ ...f, [k]: v }));
    setTest(null);
  };

  const body = (): AIConnectionInput => ({
    name: form.name.trim() || provider.label,
    provider: form.provider,
    model: form.model.trim(),
    api_base: form.api_base.trim() || null,
    api_version: form.api_version.trim() || null,
    api_key: key,
  });
  const save = useMutation({
    mutationFn: () => (connection ? api.updateAIConnection(connection.id, body()) : api.addAIConnection(body())),
    onSuccess: (data) => {
      onSaved(data);
      toast(`${body().name} saved`);
      onClose?.();
    },
  });
  const run = useMutation({
    mutationFn: () => api.testAIValues({ ...body(), id: connection?.id }),
    onMutate: () => setTest(null),
    onSuccess: setTest,
    onError: (e: Error) => setTest(failed(e)),
    onSettled: () => queryClient.invalidateQueries({ queryKey: USAGE }), // a test costs tokens too
  });

  return (
    <form
      className="flex flex-col gap-5 rounded-lg border border-border bg-bg p-4"
      onSubmit={(e) => {
        e.preventDefault();
        save.mutate();
      }}
    >
      <div className="grid gap-5 sm:grid-cols-2">
        <Field label="Provider" hint={provider.help}>
          <select className={input} value={form.provider} onChange={(e) => set("provider", e.target.value)}>
            {providers.map((p) => (
              <option key={p.id} value={p.id}>
                {p.label}
              </option>
            ))}
          </select>
        </Field>
        <Field label="Name">
          <input className={input} value={form.name} maxLength={60} onChange={(e) => set("name", e.target.value)} placeholder={provider.label} />
        </Field>
        <Field label="Model" hint={`Example: ${provider.model_placeholder}`}>
          <input
            className={input}
            value={form.model}
            onChange={(e) => set("model", e.target.value)}
            placeholder={provider.model_placeholder}
            spellCheck={false}
          />
        </Field>
        {(provider.needs_base || form.api_base) && (
          <Field label={provider.needs_base ? "Endpoint" : "Endpoint (optional)"}>
            <input
              className={input}
              value={form.api_base}
              onChange={(e) => set("api_base", e.target.value)}
              placeholder={provider.base_placeholder ?? "https://"}
              spellCheck={false}
            />
          </Field>
        )}
        {provider.needs_api_version && (
          <Field label="API version" hint="Example: 2024-10-21">
            <input className={input} value={form.api_version} onChange={(e) => set("api_version", e.target.value)} placeholder="2024-10-21" />
          </Field>
        )}
        {(provider.needs_key || connection?.api_key_set) &&
          (connection?.api_key_set && key === undefined ? (
            <div className="flex flex-col gap-2">
              <span className="text-sm font-medium text-fg">API key</span>
              <div className="flex items-center gap-3">
                <span className="flex h-10 flex-1 items-center rounded-lg border border-border bg-bg px-3 font-mono text-sm text-muted">
                  {connection.api_key_hint ? `•••• ${connection.api_key_hint}` : "Saved"}
                </span>
                <button type="button" className={secondaryButton} onClick={() => setKey("")}>
                  Replace
                </button>
              </div>
            </div>
          ) : (
            <Field label="API key">
              <input
                className={input}
                type="password"
                autoComplete="off"
                value={key ?? ""}
                onChange={(e) => {
                  setKey(e.target.value);
                  setTest(null);
                }}
                placeholder={connection?.api_key_set ? "Leave empty to remove the saved key" : "Paste your key"}
              />
            </Field>
          ))}
      </div>
      <div className="flex flex-wrap items-center gap-3">
        <button type="submit" className={primaryButton} disabled={save.isPending || !form.model.trim()}>
          {save.isPending ? "Saving" : connection ? "Save Connection" : "Add Connection"}
        </button>
        <button type="button" className={secondaryButton} disabled={run.isPending || !form.model.trim()} onClick={() => run.mutate()}>
          {run.isPending ? "Testing" : "Test Connection"}
        </button>
        {onClose && (
          <button type="button" className={textAction} onClick={onClose}>
            Cancel
          </button>
        )}
      </div>
      {test && <TestLine test={test} />}
      {save.error && (
        <p role="alert" className="text-sm text-danger">
          {save.error.message}
        </p>
      )}
    </form>
  );
}
