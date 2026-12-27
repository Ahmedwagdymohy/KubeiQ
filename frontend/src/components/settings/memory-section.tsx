"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import type { ReactNode } from "react";

import { useConfirm } from "@/components/dialog";
import { Field, input, QueryState, secondaryButton, Section, textAction } from "@/components/settings/fields";
import { useToast } from "@/components/toast";
import { TimeAgo } from "@/components/ui";
import { api, type RuleCandidate } from "@/lib/api";

const PERIODS: [number, string][] = [
  [0, "Off"],
  [30, "30 days"],
  [90, "90 days"],
  [180, "6 months"],
  [365, "1 year"],
  [730, "2 years"],
];

/** Settings › Team Memory: how long it is kept, and what the AI keeps concluding. */
export function MemorySection() {
  return (
    <Section
      id="memory"
      title="Team Memory"
      description="How incidents ended, shown the next time the same problem appears"
    >
      <div className="flex flex-col gap-8">
        <Retention />
        <Candidates />
      </div>
    </Section>
  );
}

function Retention() {
  const queryClient = useQueryClient();
  const toast = useToast();
  const confirm = useConfirm();
  const settings = useQuery({ queryKey: ["memory", "settings"], queryFn: api.memorySettings });
  const save = useMutation({
    mutationFn: api.saveMemorySettings,
    onSuccess: (next) => {
      queryClient.setQueryData(["memory", "settings"], next);
      void queryClient.invalidateQueries({ queryKey: ["memory", "candidates"] });
      void queryClient.invalidateQueries({ queryKey: ["incidents"] });
      toast("Saved");
    },
    onError: (e) => toast.error((e as Error).message),
  });
  const days = settings.data?.days;
  const labelOf = (value: number) => PERIODS.find(([d]) => d === value)?.[1] ?? `${value} days`;
  const change = async (next: number) => {
    if (days === undefined || next === days) return;
    const ok =
      next > days ||
      (await confirm({
        title: next ? `Keep only ${labelOf(next)}?` : "Turn Team Memory off?",
        text: next
          ? "Older incidents and their notes are deleted now. This cannot be undone"
          : "Everything it remembers is deleted now, notes included. This cannot be undone",
        action: next ? "Delete Older" : "Turn Off",
        danger: true,
      }));
    if (ok) save.mutate(next);
  };
  return (
    <>
      <QueryState query={settings} rows={1} title="The Team Memory settings did not load" />
      {days !== undefined && (
        <Field label="Keep for" hint="Watch must be on: it sees when an incident is over">
          <select
            className={`${input} sm:max-w-48`}
            value={days}
            disabled={save.isPending}
            onChange={(e) => void change(Number(e.target.value))}
          >
            {PERIODS.map(([value, label]) => (
              <option key={value} value={value}>
                {label}
              </option>
            ))}
            {!PERIODS.some(([value]) => value === days) && <option value={days}>{days} days</option>}
          </select>
        </Field>
      )}
    </>
  );
}

function Candidates() {
  const candidates = useQuery({ queryKey: ["memory", "candidates"], queryFn: api.ruleCandidates });
  return (
    <div className="flex flex-col gap-4">
      <div className="flex flex-col gap-1">
        <h2 className="text-sm font-medium">Rule Candidates</h2>
        <p className="text-sm text-muted">
          What the AI concluded at least 3 times about the same problem. Nothing becomes a rule by itself
        </p>
      </div>
      <QueryState query={candidates} rows={3} title="The rule candidates did not load" />
      {candidates.data?.length === 0 && (
        <p className="rounded-lg border border-border bg-bg px-4 py-6 text-sm text-muted">
          No conclusion has come back often enough yet
        </p>
      )}
      {(candidates.data?.length ?? 0) > 0 && (
        <ul className="flex flex-col rounded-lg border border-border bg-bg">
          {candidates.data?.map((c) => <Candidate key={`${c.cluster_id}|${c.signature}`} candidate={c} />)}
        </ul>
      )}
    </div>
  );
}

function Candidate({ candidate: c }: { candidate: RuleCandidate }) {
  const queryClient = useQueryClient();
  const toast = useToast();
  const dismiss = useMutation({
    mutationFn: () => api.dismissCandidate(c.cluster_id, c.signature),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ["memory", "candidates"] });
      toast("Dismissed");
    },
    onError: (e) => toast.error((e as Error).message),
  });
  const copy = () =>
    navigator.clipboard
      ?.writeText(c.text)
      .then(() => toast("Copied as Markdown"))
      .catch(() => toast.error("Could not copy. Your browser blocked the clipboard"));
  return (
    <li className="flex flex-col gap-2 border-t border-border/70 px-4 py-4 first:border-t-0">
      <p className="text-sm font-medium text-fg [overflow-wrap:anywhere]">{c.conclusion}</p>
      <p className="text-[13px] text-subtle [overflow-wrap:anywhere]">
        {c.times} of {c.asked} times · {c.confidence}% confidence on average · last <TimeAgo value={c.last_at} />
        {" · "}
        <span className="font-mono text-xs">{c.workload}</span> on {c.cluster}
      </p>
      <details className="group">
        <summary className="flex cursor-pointer select-none items-baseline gap-2 text-sm text-muted hover:text-fg">
          <span aria-hidden="true" className="text-subtle transition-transform group-open:rotate-90">
            ›
          </span>
          What Supports It
        </summary>
        <dl className="mt-2 flex flex-col gap-3 text-sm">
          <Fact label="Found as">
            {c.type}
            {c.reason && `: ${c.reason}`}
            {c.reason.includes("#") && <span className="text-subtle"> (# differs each time)</span>}
          </Fact>
          {c.evidence.length > 0 && <Lines label="Evidence" items={c.evidence} />}
          {c.fix.length > 0 && <Lines label="Fix it suggested" items={c.fix} />}
          {c.resolved && <Fact label="How it ended">{c.resolved}</Fact>}
          {c.others.length > 0 && <Lines label="Other conclusions" items={c.others} plain />}
        </dl>
      </details>
      <div className="flex flex-wrap items-center gap-4 pt-1">
        <button type="button" onClick={copy} className={secondaryButton}>
          Copy as Markdown
        </button>
        <button type="button" onClick={() => dismiss.mutate()} disabled={dismiss.isPending} className={textAction}>
          Dismiss
        </button>
      </div>
    </li>
  );
}

function Fact({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div className="flex flex-col gap-0.5">
      <dt className="text-[13px] text-subtle">{label}</dt>
      <dd className="text-fg/90 [overflow-wrap:anywhere]">{children}</dd>
    </div>
  );
}

function Lines({ label, items, plain = false }: { label: string; items: string[]; plain?: boolean }) {
  return (
    <Fact label={label}>
      <ul className={`flex flex-col gap-1 ${plain ? "" : "font-mono text-[13px]"}`}>
        {items.map((item, i) => (
          <li key={i}>{item}</li>
        ))}
      </ul>
    </Fact>
  );
}
