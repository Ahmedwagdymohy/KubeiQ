"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";

import { AIConnections } from "@/components/settings/ai-connections";
import { AIUsagePanel } from "@/components/settings/ai-usage";
import { Field, input, primaryButton, QueryState, Section, Switch } from "@/components/settings/fields";
import { useToast } from "@/components/toast";
import { Dot } from "@/components/ui";
import { api, type AIChoices, type AIConnection, type AISettings } from "@/lib/api";

export function AISection() {
  const settings = useQuery({ queryKey: ["settings", "ai"], queryFn: api.aiSettings });
  const providers = useQuery({ queryKey: ["settings", "providers"], queryFn: api.providers });

  return (
    <Section
      id="ai"
      title="AI Model"
      description="KubeiQ finds known problems without AI. With a model it also investigates the unclear ones and writes the fix. Keys are encrypted and never shown again"
      aside={settings.data && <InUse saved={settings.data} />}
    >
      <QueryState query={settings} rows={6} title="The AI settings did not load" />
      {settings.data && <QueryState query={providers} rows={6} title="The providers did not load" />}
      {settings.data && providers.data && (
        <div className="flex flex-col gap-6">
          <AIConnections saved={settings.data} providers={providers.data} />
          {/* Start again from the saved values only when those changed, not on every refresh. */}
          <ChoicesForm key={JSON.stringify(choicesOf(settings.data))} saved={settings.data} />
          <AIUsagePanel />
        </div>
      )}
    </Section>
  );
}

function choicesOf(s: AISettings): AIChoices {
  return {
    enabled: s.enabled,
    default_id: s.default_id,
    investigation_id: s.investigation_id,
    simple_id: s.simple_id,
    fallback: s.fallback,
    max_incidents: s.max_incidents,
    max_steps: s.max_steps,
    daily_tokens: s.daily_tokens,
    daily_cost: s.daily_cost,
  };
}

function InUse({ saved }: { saved: AISettings }) {
  const split = saved.simple_model && saved.simple_model !== saved.active_model;
  return (
    <div className="flex items-start gap-2 rounded-lg border border-border px-3 py-2.5">
      <span className="flex h-5 items-center">
        <Dot tone={saved.active_model ? "healthy" : "info"} />
      </span>
      {saved.active_model ? (
        <span className="flex min-w-0 flex-col gap-0.5">
          <span>
            <span className="text-fg">In use: </span>
            <code className="break-all font-mono text-[13px] text-fg">{saved.active_model}</code>
          </span>
          {split && (
            <span>
              Simple work: <code className="break-all font-mono text-[13px]">{saved.simple_model}</code>
            </span>
          )}
        </span>
      ) : (
        <span>AI is off. Investigations run without a model</span>
      )}
    </div>
  );
}

/** The switch, which connection does what, and the limits: saved together. */
function ChoicesForm({ saved }: { saved: AISettings }) {
  const queryClient = useQueryClient();
  const toast = useToast();
  const [form, setForm] = useState<AIChoices>(() => choicesOf(saved));
  const save = useMutation({
    mutationFn: () => api.saveAISettings(form),
    onSuccess: (data) => {
      queryClient.setQueryData(["settings", "ai"], data);
      queryClient.invalidateQueries({ queryKey: ["ai-status"] });
      toast("AI settings saved");
    },
  });
  const set = <K extends keyof AIChoices>(k: K, v: AIChoices[K]) => setForm((f) => ({ ...f, [k]: v }));
  const several = saved.connections.length > 1;
  const routed = [form.investigation_id, form.simple_id].some((id) => id && id !== form.default_id);
  const number = (k: "max_incidents" | "max_steps" | "daily_tokens", min: number, max?: number, step?: number) => (
    <input
      className={input}
      type="number"
      min={min}
      max={max}
      step={step}
      value={form[k]}
      onChange={(e) => set(k, Math.max(min, Math.round(Number(e.target.value))))}
    />
  );

  return (
    <form
      className="flex flex-col gap-6 border-t border-border pt-6"
      onSubmit={(e) => {
        e.preventDefault();
        save.mutate();
      }}
    >
      <Switch
        checked={form.enabled}
        onChange={(v) => set("enabled", v)}
        label="Use AI to investigate problems KubeiQ cannot explain on its own"
      />
      <div className={`flex flex-col gap-6 ${form.enabled ? "" : "pointer-events-none opacity-50"}`} inert={!form.enabled}>
        {several && (
          <div className="flex flex-col gap-4">
            <h2 className="text-sm font-medium">Which Model Does What</h2>
            <div className="grid gap-5 sm:grid-cols-3">
              <Pick label="Default" value={form.default_id} connections={saved.connections} onChange={(id) => set("default_id", id)} />
              <Pick
                label="Investigations"
                hint="Also Watch, chat, the assistant and security fixes"
                value={form.investigation_id}
                connections={saved.connections}
                onChange={(id) => set("investigation_id", id)}
                orDefault
              />
              <Pick
                label="Simple work"
                hint="Log analysis, the security summary and sentences in alerts. A cheaper model is enough"
                value={form.simple_id}
                connections={saved.connections}
                onChange={(id) => set("simple_id", id)}
                orDefault
              />
            </div>
            {routed && (
              <div className="flex flex-col gap-1.5">
                <Switch checked={form.fallback} onChange={(v) => set("fallback", v)} label="Ask the default model when the chosen one does not answer" />
                <p className="pl-12 text-[13px] text-subtle">
                  The same cluster data then goes to the default model&apos;s provider. The result says which model answered
                </p>
              </div>
            )}
          </div>
        )}
        <div className="flex flex-col gap-4">
          <h2 className="text-sm font-medium">Limits</h2>
          <div className="grid gap-5 sm:grid-cols-2">
            <Field label="AI investigations per scan" hint="The rest are diagnosed without a model">
              {number("max_incidents", 0, 20)}
            </Field>
            <Field label="Steps per investigation" hint="How many lookups the AI may do per issue">
              {number("max_steps", 1, 20)}
            </Field>
            <Field label="Daily token budget" hint="For all AI work in a day (UTC). 0 means no limit">
              {number("daily_tokens", 0, undefined, 10000)}
            </Field>
            <Field label="Daily cost budget, in US dollars" hint="Counts only models whose price is known. 0 means no limit">
              <input
                className={input}
                type="number"
                min={0}
                step="any"
                value={form.daily_cost}
                onChange={(e) => set("daily_cost", Math.max(0, Number(e.target.value)))}
              />
            </Field>
          </div>
          <p className="text-[13px] text-subtle">When a budget is reached, KubeiQ diagnoses without a model until tomorrow</p>
        </div>
      </div>
      {save.error && (
        <p role="alert" className="text-sm text-danger">
          {(save.error as Error).message}
        </p>
      )}
      <button type="submit" className={`${primaryButton} self-start`} disabled={save.isPending}>
        {save.isPending ? "Saving" : "Save"}
      </button>
    </form>
  );
}

function Pick({
  label,
  hint,
  value,
  connections,
  onChange,
  orDefault = false,
}: {
  label: string;
  hint?: string;
  value: string | null;
  connections: AIConnection[];
  onChange: (id: string | null) => void;
  orDefault?: boolean;
}) {
  return (
    <Field label={label} hint={hint}>
      <select className={input} value={value ?? ""} onChange={(e) => onChange(e.target.value || null)}>
        {orDefault && <option value="">Same as default</option>}
        {!orDefault && value === null && <option value="">Choose one</option>}
        {connections.map((c) => (
          <option key={c.id} value={c.id}>
            {c.name}
          </option>
        ))}
      </select>
    </Field>
  );
}
