"use client";

import { useMutation, useQuery } from "@tanstack/react-query";
import { useState } from "react";

import { ChevronDownIcon, ChevronIcon } from "@/components/icons";
import { objectHref, targetLabel } from "@/components/security/shared";
import { CodeBlock, TimeAgo } from "@/components/ui";
import {
  admissionApi,
  type Admission,
  type AdmissionPolicy,
  type PolicyAction,
  type PolicyDraft,
  type PolicyEngine,
  type PolicyExceptionRow,
} from "@/lib/security-api";

const ENGINES: Record<PolicyEngine, string> = { kyverno: "Kyverno", gatekeeper: "Gatekeeper", kubernetes: "Kubernetes" };
const ACTIONS: Record<PolicyAction, { label: string; tone: string }> = {
  enforce: { label: "Refuses", tone: "text-fg" },
  warn: { label: "Warns", tone: "text-muted" },
  audit: { label: "Reports", tone: "text-muted" },
  off: { label: "Not bound", tone: "text-warning" },
};
const ENDS: Record<PolicyExceptionRow["state"], { label: string; tone: string }> = {
  expired: { label: "Ended", tone: "text-danger" },
  none: { label: "Never ends", tone: "text-warning" },
  soon: { label: "Ends soon", tone: "text-warning" },
  ok: { label: "Ends", tone: "text-muted" },
};
const FIELD = "h-9 rounded-lg border border-control bg-bg px-2.5 text-sm outline-none focus:border-accent";
const PRIMARY = "flex h-9 w-fit items-center rounded-lg bg-accent px-4 text-sm font-semibold text-accent-ink hover:bg-accent-strong disabled:opacity-60";

/** A draft: the file, what to know about it, and a pull request when a repository is connected. */
function DraftResult({ cluster, draft, title, canPropose }: { cluster: string; draft: PolicyDraft; title: string; canPropose: boolean }) {
  const propose = useMutation({ mutationFn: () => admissionApi.propose(cluster, { title, filename: draft.filename, yaml: draft.yaml }) });
  return (
    <div className="flex flex-col gap-3">
      <CodeBlock text={draft.yaml} className="max-h-96" />
      <ul className="flex list-disc flex-col gap-1 pl-5 text-sm text-muted">
        {draft.notes.map((note) => (
          <li key={note}>{note}</li>
        ))}
        <li>KubeiQ does not apply it. Review it and add it the way you add your other manifests</li>
      </ul>
      {canPropose &&
        (propose.data ? (
          <a href={propose.data.url} target="_blank" rel="noreferrer" className="text-sm font-medium text-accent hover:underline">
            Pull request opened
          </a>
        ) : (
          <button type="button" onClick={() => propose.mutate()} disabled={propose.isPending} className={PRIMARY}>
            {propose.isPending ? "Opening" : "Open a pull request"}
          </button>
        ))}
      {propose.error && <p className="text-sm text-danger">{propose.error.message}</p>}
    </div>
  );
}

/** Write a policy from a fixed list. For Kyverno only its CEL kind; or Kubernetes' own, which needs no engine. */
function DraftPolicy({ cluster, data }: { cluster: string; data: Admission }) {
  const templates = useQuery({ queryKey: ["admission-templates"], queryFn: admissionApi.templates, staleTime: Infinity });
  const [template, setTemplate] = useState("no-privileged");
  const [engine, setEngine] = useState<"kyverno" | "kubernetes">(data.engines.kyverno ? "kyverno" : "kubernetes");
  const [enforce, setEnforce] = useState(false);
  const [values, setValues] = useState("");
  const [label, setLabel] = useState("");
  const chosen = templates.data?.find((t) => t.id === template);
  const draft = useMutation({
    mutationFn: () => {
      const [key, value] = label.split("=").map((part) => part.trim());
      const labels: Record<string, string> = key && value ? { [key]: value } : {};
      return admissionApi.draft(cluster, { template, engine, enforce, values: values.split(/[\s,]+/).filter(Boolean), labels });
    },
  });
  return (
    <section className="flex flex-col gap-3">
      <div>
        <h2 className="text-base font-semibold">Draft a policy</h2>
        <p className="max-w-3xl text-sm text-muted">KubeiQ writes the file. You review it and apply it through Git, so the policy has an owner and a history.</p>
      </div>
      <form
        className="flex max-w-3xl flex-col gap-3 rounded-lg border border-border p-4"
        onSubmit={(e) => {
          e.preventDefault();
          draft.mutate();
        }}
      >
        <div className="grid gap-3 sm:grid-cols-2">
          <label className="flex flex-col gap-1 text-sm">
            <span className="text-muted">Policy</span>
            <select value={template} onChange={(e) => { setTemplate(e.target.value); draft.reset(); }} className={FIELD}>
              <optgroup label="Every pod">
                {(templates.data ?? []).filter((t) => t.pack !== "ai").map((t) => (
                  <option key={t.id} value={t.id}>
                    {t.title}
                  </option>
                ))}
              </optgroup>
              <optgroup label="AI workloads">
                {(templates.data ?? []).filter((t) => t.pack === "ai").map((t) => (
                  <option key={t.id} value={t.id}>
                    {t.title}
                  </option>
                ))}
              </optgroup>
            </select>
          </label>
          <label className="flex flex-col gap-1 text-sm">
            <span className="text-muted">Written for</span>
            <select value={engine} onChange={(e) => { setEngine(e.target.value as typeof engine); draft.reset(); }} className={FIELD}>
              <option value="kyverno">Kyverno (ValidatingPolicy)</option>
              <option value="kubernetes">Kubernetes itself (ValidatingAdmissionPolicy)</option>
            </select>
          </label>
        </div>
        {chosen && <p className="text-sm text-muted">{chosen.why}</p>}
        {chosen?.values && (
          <label className="flex flex-col gap-1 text-sm">
            <span className="text-muted">Your {chosen.values}, separated by spaces</span>
            <input value={values} onChange={(e) => setValues(e.target.value)} placeholder={chosen.example ?? ""} className={`${FIELD} font-mono`} />
          </label>
        )}
        <label className="flex flex-col gap-1 text-sm">
          <span className="text-muted">Only pods with this label (empty for every pod)</span>
          <input value={label} onChange={(e) => setLabel(e.target.value)} placeholder={chosen?.pack === "ai" ? "kubeiq.io/ai-role=agent" : "key=value"} className={`${FIELD} font-mono`} />
        </label>
        <label className="flex items-center gap-2 text-sm text-muted">
          <input type="checkbox" checked={enforce} onChange={(e) => setEnforce(e.target.checked)} className="accent-accent" />
          Refuse pods that break it. Leave off to only report at first
        </label>
        {draft.error && <p className="text-sm text-danger">{draft.error.message}</p>}
        <button type="submit" disabled={draft.isPending || !templates.data} className={PRIMARY}>
          Write the policy
        </button>
        {draft.data && <DraftResult cluster={cluster} draft={draft.data} title={`Add policy: ${chosen?.title ?? template}`} canPropose={data.can_propose} />}
      </form>
    </section>
  );
}

/** An exception for one policy in one namespace. It must end: 90 days at most. */
function DraftException({ cluster, policy, data, onClose }: { cluster: string; policy: AdmissionPolicy; data: Admission; onClose: () => void }) {
  const [namespace, setNamespace] = useState("");
  const [names, setNames] = useState("");
  const [days, setDays] = useState(30);
  const [reason, setReason] = useState("");
  const draft = useMutation({
    mutationFn: () => admissionApi.exception(cluster, { policy: policy.name, kind: policy.kind, namespace, names: names.split(/[\s,]+/).filter(Boolean), days, reason }),
  });
  return (
    <form
      className="flex flex-col gap-3 border-t border-border/70 bg-surface/50 px-4 py-4"
      onSubmit={(e) => {
        e.preventDefault();
        draft.mutate();
      }}
    >
      <div className="grid gap-3 sm:grid-cols-[1fr_1fr_120px]">
        <label className="flex flex-col gap-1 text-sm">
          <span className="text-muted">Namespace</span>
          <input value={namespace} onChange={(e) => setNamespace(e.target.value)} className={`${FIELD} font-mono`} required />
        </label>
        <label className="flex flex-col gap-1 text-sm">
          <span className="text-muted">Pods (empty for all; web-* for a workload)</span>
          <input value={names} onChange={(e) => setNames(e.target.value)} className={`${FIELD} font-mono`} />
        </label>
        <label className="flex flex-col gap-1 text-sm">
          <span className="text-muted">Ends in (days)</span>
          <input type="number" min={1} max={90} value={days} onChange={(e) => setDays(Number(e.target.value))} className={FIELD} />
        </label>
      </div>
      <label className="flex flex-col gap-1 text-sm">
        <span className="text-muted">Why it is needed</span>
        <input value={reason} onChange={(e) => setReason(e.target.value)} maxLength={300} className={FIELD} required minLength={3} />
      </label>
      {draft.error && <p className="text-sm text-danger">{draft.error.message}</p>}
      <div className="flex gap-3">
        <button type="submit" disabled={draft.isPending} className={PRIMARY}>
          Write the exception
        </button>
        <button type="button" onClick={onClose} className="text-sm text-muted hover:text-fg">
          Close
        </button>
      </div>
      {draft.data && <DraftResult cluster={cluster} draft={draft.data} title={`Exception to ${policy.name} in ${namespace}`} canPropose={data.can_propose} />}
    </form>
  );
}

/** Policies: what the cluster's admission policies are, what breaks them, and which exceptions are open. */
export function AdmissionView({ cluster }: { cluster: string }) {
  const data = useQuery({ queryKey: ["security-admission", cluster], queryFn: () => admissionApi.get(cluster) });
  const [open, setOpen] = useState<string | null>(null);
  const [excepting, setExcepting] = useState<string | null>(null);
  if (data.isPending) return <p className="text-sm text-muted">Reading the cluster&apos;s policies</p>;
  if (data.error) return <p className="text-sm text-danger">{data.error.message}</p>;
  const state = data.data;
  const engines = (Object.keys(ENGINES) as PolicyEngine[]).filter((e) => state.engines[e] && state.policies.some((p) => p.engine === e));
  const key = (p: AdmissionPolicy) => `${p.engine}/${p.namespace ?? ""}/${p.name}`;
  const legacy = state.policies.filter((p) => p.legacy).length;
  const needDecision = state.exceptions.filter((e) => e.state !== "ok");

  return (
    <div className="flex flex-col gap-8">
      {state.problem && <p className="rounded-lg bg-danger-soft px-4 py-3 text-sm text-danger">The cluster could not be read: {state.problem}</p>}
      {state.notes.map((note) => (
        <p key={note} className="rounded-lg bg-surface px-4 py-3 text-sm text-muted">
          {note}
        </p>
      ))}

      <section className="flex flex-col gap-3">
        <div>
          <h2 className="text-base font-semibold">Policies</h2>
          <p className="text-sm text-muted">
            {state.policies.length === 0
              ? "This cluster has no admission policies KubeiQ can read. Nothing stops a risky pod from being created."
              : `${state.policies.length} from ${engines.map((e) => ENGINES[e]).join(", ")}. KubeiQ reads them; it does not change them.`}
          </p>
        </div>
        {legacy > 0 && (
          <p className="max-w-3xl text-sm text-subtle">
            {legacy} {legacy === 1 ? "is a" : "are"} Kyverno ClusterPolicy or Policy, the kind Kyverno is replacing with ValidatingPolicy. They keep working until the
            Kyverno release that removes them.
          </p>
        )}
        {state.policies.length > 0 && (
          <ul className="flex flex-col overflow-hidden rounded-lg border border-border">
            {state.policies.map((p) => {
              const id = key(p);
              const broken = state.violations.filter((v) => v.engine === p.engine && v.policy === p.name);
              return (
                <li key={id} className="border-t border-border/70 first:border-t-0">
                  <div className="grid items-center gap-x-4 gap-y-1 px-4 py-3 text-sm md:grid-cols-[minmax(0,1.5fr)_110px_100px_130px_auto]">
                    <button type="button" onClick={() => setOpen(open === id ? null : id)} aria-expanded={open === id} disabled={broken.length === 0 && !p.description} className="flex min-w-0 items-center gap-2 text-left">
                      {open === id ? <ChevronDownIcon className="shrink-0 text-subtle" /> : <ChevronIcon className="shrink-0 text-subtle" />}
                      <span className="flex min-w-0 flex-col">
                        <span className="truncate font-medium">{p.title || p.name}</span>
                        <span className="truncate font-mono text-xs text-subtle">
                          {p.kind} {p.namespace ? `${p.namespace}/` : ""}
                          {p.name}
                        </span>
                      </span>
                    </button>
                    <span className="text-muted">{ENGINES[p.engine]}</span>
                    <span className={ACTIONS[p.action].tone}>{ACTIONS[p.action].label}</span>
                    <span className={p.violations ? "font-medium text-danger" : "text-subtle"}>
                      {p.violations == null ? "Not reported" : p.violations === 0 ? "Nothing breaks it" : `${p.violations} ${p.violations === 1 ? "object breaks" : "objects break"} it`}
                    </span>
                    {p.engine === "kyverno" ? (
                      <button type="button" onClick={() => setExcepting(excepting === id ? null : id)} className="justify-self-start text-sm text-accent hover:underline md:justify-self-end">
                        Exception
                      </button>
                    ) : (
                      <span />
                    )}
                  </div>
                  {excepting === id && <DraftException cluster={cluster} policy={p} data={state} onClose={() => setExcepting(null)} />}
                  {open === id && (
                    <div className="flex flex-col gap-2 border-t border-border/70 bg-surface/50 px-4 py-3 text-sm">
                      {p.description && <p className="max-w-3xl text-muted">{p.description}</p>}
                      {p.ready === false && <p className="text-warning">The engine reports this policy as not ready, so it may not be applied.</p>}
                      <ul className="flex flex-col">
                        {broken.slice(0, 50).map((v, i) => {
                          const href = objectHref(cluster, v.target);
                          return (
                            <li key={`${v.target.kind}/${v.target.namespace}/${v.target.name}/${v.rule}/${i}`} className="grid gap-x-4 border-t border-border/50 py-2 first:border-t-0 md:grid-cols-[minmax(0,1fr)_minmax(0,1.4fr)]">
                              {href ? (
                                <a href={href} className="truncate font-mono text-xs text-accent hover:underline">
                                  {v.target.kind} {targetLabel(v.target)}
                                </a>
                              ) : (
                                <span className="truncate font-mono text-xs">
                                  {v.target.kind} {targetLabel(v.target)}
                                </span>
                              )}
                              <span className="text-muted">{v.message}</span>
                            </li>
                          );
                        })}
                      </ul>
                      {broken.length > 50 && <p className="text-xs text-subtle">The first 50 of {broken.length}.</p>}
                    </div>
                  )}
                </li>
              );
            })}
          </ul>
        )}
      </section>

      {(state.exceptions.length > 0 || state.engines.kyverno) && (
        <section className="flex flex-col gap-3">
          <div>
            <h2 className="text-base font-semibold">Exceptions</h2>
            <p className="text-sm text-muted">
              {state.exceptions.length === 0
                ? "No exception is open."
                : needDecision.length === 0
                  ? `${state.exceptions.length} open, each with an end date.`
                  : `${needDecision.length} of ${state.exceptions.length} need a decision: ended, ending within 14 days, or without an end.`}
            </p>
          </div>
          {state.exceptions.length > 0 && (
            <ul className="flex flex-col overflow-hidden rounded-lg border border-border text-sm">
              {state.exceptions.map((e) => (
                <li key={`${e.namespace}/${e.name}`} className="grid items-center gap-x-4 gap-y-1 border-t border-border/70 px-4 py-2.5 first:border-t-0 md:grid-cols-[minmax(0,1fr)_minmax(0,1fr)_200px]">
                  <span className="truncate font-mono text-xs">
                    {e.namespace ? `${e.namespace}/` : ""}
                    {e.name}
                  </span>
                  <span className="truncate text-muted">{e.policies.join(", ") || "No policy named"}</span>
                  <span className={ENDS[e.state].tone}>
                    {ENDS[e.state].label} {e.expires_at && <TimeAgo value={e.expires_at} />}
                    {e.state === "expired" && e.removed_by_engine && " (Kyverno should have removed it)"}
                  </span>
                </li>
              ))}
            </ul>
          )}
        </section>
      )}

      <DraftPolicy cluster={cluster} data={state} />
    </div>
  );
}
