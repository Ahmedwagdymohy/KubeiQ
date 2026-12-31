"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";

import { Field, input, primaryButton, QueryState, secondaryButton, textAction } from "@/components/settings/fields";
import { useToast } from "@/components/toast";
import { PreviewNote } from "@/components/ui";
import { api, type Cluster, type MetricsCandidate, type MetricsConfig, type MetricsTest } from "@/lib/api";

type Draft = { config: MetricsConfig; secret: string };
const EMPTY: MetricsConfig = { mode: "service", scheme: "http", auth: "none" };

const sameService = (config: MetricsConfig, c: MetricsCandidate) =>
  config.mode === "service" && config.namespace === c.namespace && config.service === c.service && config.port === c.port;

/**
 * Where this cluster's Prometheus-compatible metrics are: a Service in the cluster, read through
 * the cluster's own connection, or an address KubeiQ can reach. Test before saving.
 */
export function MetricsTab({ cluster, onSaved }: { cluster: Cluster; onSaved: () => void }) {
  const queryClient = useQueryClient();
  const toast = useToast();
  const saved = useQuery({ queryKey: ["metrics", "source", cluster.id], queryFn: () => api.metricsSource(cluster.id) });
  const found = useQuery({ queryKey: ["metrics", "discover", cluster.id], queryFn: () => api.metricsCandidates(cluster.id) });
  const [draft, setDraft] = useState<Draft | null>(null);
  const config = draft?.config ?? saved.data?.config ?? EMPTY;
  const secret = draft?.secret ?? "";
  const set = (next: Partial<MetricsConfig>) => {
    test.reset();
    setDraft({ config: { ...config, ...next }, secret });
  };
  // An empty secret field means "keep the saved one": the form never gets it back.
  const body = () => ({ config, secret: secret || (saved.data?.secret_set ? null : "") });
  const done = (message: string) => {
    queryClient.invalidateQueries({ queryKey: ["metrics"] });
    toast(message);
    onSaved();
  };
  const test = useMutation({ mutationFn: () => api.testMetricsSource(cluster.id, body()) });
  const save = useMutation({ mutationFn: () => api.saveMetricsSource(cluster.id, body()), onSuccess: () => done("Metrics saved") });
  const remove = useMutation({ mutationFn: () => api.removeMetricsSource(cluster.id), onSuccess: () => done("Metrics disconnected") });

  if (saved.isPending || saved.error) return <QueryState query={saved} rows={4} title="This cluster's metrics did not load" />;
  const complete = config.mode === "url" ? Boolean(config.url) : Boolean(config.namespace && config.service && config.port);

  return (
    <>
      <p className="text-sm text-muted">
        Connect Prometheus, Thanos, Mimir, VictoriaMetrics or any endpoint that speaks the Prometheus API. Cluster Doctor then checks CPU
        throttling, memory before a kill and errors after a rollout, and Cluster Manager shows history. KubeiQ only reads
      </p>
      <PreviewNote untried="with Thanos, Mimir, VictoriaMetrics or Grafana Cloud. Prometheus in the cluster works" />

      <div role="radiogroup" aria-label="Where the metrics are" className="flex gap-2">
        {(
          [
            ["service", "A Service in this cluster"],
            ["url", "An address"],
          ] as const
        ).map(([mode, label]) => (
          <button
            key={mode}
            type="button"
            role="radio"
            aria-checked={config.mode === mode}
            onClick={() => set({ mode, auth: mode === "service" ? "none" : config.auth })}
            className={`rounded-lg border px-3 py-1.5 text-sm transition-colors ${
              config.mode === mode ? "border-accent bg-accent/5 font-medium text-fg" : "border-border text-muted hover:border-subtle hover:text-fg"
            }`}
          >
            {label}
          </button>
        ))}
      </div>

      {config.mode === "service" ? (
        <>
          {found.data && found.data.length > 0 && (
            <div className="flex flex-col gap-2">
              <span className="text-sm font-medium">Found in this cluster</span>
              <ul className="flex flex-col divide-y divide-border rounded-lg border border-border">
                {found.data.map((c) => (
                  <li key={`${c.namespace}/${c.service}`} className="flex items-center gap-3 px-3 py-2 text-sm">
                    <span className="min-w-0 flex-1 truncate">
                      {c.product} <span className="font-mono text-[13px] text-muted">{c.namespace}/{c.service}:{c.port}</span>
                    </span>
                    {sameService(config, c) ? (
                      <span className="text-subtle">Selected</span>
                    ) : (
                      <button type="button" className={textAction} onClick={() => set({ namespace: c.namespace, service: c.service, port: c.port })}>
                        Use
                      </button>
                    )}
                  </li>
                ))}
              </ul>
            </div>
          )}
          <div className="grid gap-4 sm:grid-cols-[1fr_1fr_7rem]">
            <Field label="Namespace">
              <input className={input} value={config.namespace ?? ""} onChange={(e) => set({ namespace: e.target.value.trim() || null })} placeholder="monitoring" />
            </Field>
            <Field label="Service">
              <input className={input} value={config.service ?? ""} onChange={(e) => set({ service: e.target.value.trim() || null })} placeholder="prometheus-operated" />
            </Field>
            <Field label="Port">
              <input
                className={`${input} tabular-nums`}
                inputMode="numeric"
                value={config.port ?? ""}
                onChange={(e) => set({ port: Number(e.target.value.replace(/\D/g, "")) || null })}
                placeholder="9090"
              />
            </Field>
          </div>
          <p className="text-[13px] text-subtle">
            Read through the cluster&apos;s connection, so nothing new is exposed. The account KubeiQ uses needs to reach this one Service. See the guide
            for the rule to add
          </p>
        </>
      ) : (
        <>
          <Field label="Address" hint="Where the API answers, without /api/v1. For Grafana Cloud or Mimir, include the path they give you">
            <input className={input} type="url" value={config.url ?? ""} onChange={(e) => set({ url: e.target.value.trim() || null })} placeholder="https://prometheus.example.com" />
          </Field>
          <div className="grid gap-4 sm:grid-cols-[10rem_1fr]">
            <Field label="Sign-in">
              <select className={input} value={config.auth ?? "none"} onChange={(e) => set({ auth: e.target.value as MetricsConfig["auth"] })}>
                <option value="none">None</option>
                <option value="bearer">Token</option>
                <option value="basic">User and password</option>
              </select>
            </Field>
            {config.auth === "basic" && (
              <Field label="User">
                <input className={input} value={config.username ?? ""} onChange={(e) => set({ username: e.target.value || null })} autoComplete="off" />
              </Field>
            )}
          </div>
          {config.auth && config.auth !== "none" && (
            <Field label={config.auth === "basic" ? "Password" : "Token"}>
              <input
                className={`${input} font-mono text-[13px]`}
                type="password"
                value={secret}
                onChange={(e) => {
                  test.reset();
                  setDraft({ config, secret: e.target.value });
                }}
                placeholder={saved.data?.secret_set ? "Configured" : ""}
                autoComplete="new-password"
              />
            </Field>
          )}
        </>
      )}

      {test.data && <TestResult result={test.data} />}
      {(test.error || save.error || remove.error) && (
        <p className="text-sm text-danger">{((test.error || save.error || remove.error) as Error).message}</p>
      )}

      <div className="flex flex-wrap items-center gap-3">
        <button type="button" className={primaryButton} disabled={!complete || save.isPending} onClick={() => save.mutate()}>
          {save.isPending ? "Saving" : "Save Metrics"}
        </button>
        <button type="button" className={secondaryButton} disabled={!complete || test.isPending} onClick={() => test.mutate()}>
          {test.isPending ? "Testing" : "Test"}
        </button>
        {saved.data && (
          <button type="button" className={`${textAction} ml-auto`} disabled={remove.isPending} onClick={() => remove.mutate()}>
            Disconnect
          </button>
        )}
      </div>
    </>
  );
}

function TestResult({ result }: { result: MetricsTest }) {
  if (!result.ok) return <p className="text-sm text-danger">{result.detail ?? "The endpoint did not answer"}</p>;
  const missing = [
    !result.containers && "container CPU and memory",
    result.containers && !result.throttling && "CPU throttling",
    !result.kube_state && "kube-state-metrics",
  ].filter(Boolean);
  return (
    <div className="flex flex-col gap-1 text-sm">
      <span className="text-healthy">Connected · {result.targets} targets</span>
      {missing.length > 0 && <span className="text-muted">Not found here: {missing.join(", ")}. The checks that need them are skipped</span>}
    </div>
  );
}
