"use client";

import { useQuery } from "@tanstack/react-query";
import { useState } from "react";

import { api } from "@/lib/api";
import { evidenceApi, type EvidenceCoverage, type EvidenceFramework } from "@/lib/evidence-api";

const COVERAGE: Record<EvidenceCoverage, { label: string; tone: string }> = {
  evidence: { label: "Evidence available", tone: "text-healthy" },
  partial: { label: "Some evidence", tone: "text-warning" },
  none: { label: "No evidence yet", tone: "text-subtle" },
};
const SHORT: Record<EvidenceFramework, string> = { nis2: "NIS2", dora: "DORA", cra: "CRA" };

/**
 * Settings, Activity: what KubeiQ already records, mapped to NIS2, DORA and the CRA, as a file for
 * an auditor. Shown only when the license includes it.
 */
export function EvidencePacks() {
  const plan = useQuery({ queryKey: ["plan"], queryFn: api.plan });
  const licensed = Boolean(plan.data?.features.includes("evidence-packs"));
  const [days, setDays] = useState(90);
  const [framework, setFramework] = useState<EvidenceFramework>("nis2");
  const data = useQuery({ queryKey: ["evidence", days], queryFn: () => evidenceApi.overview(days), enabled: licensed, retry: false });
  if (!licensed || !data.data) return null;
  const chosen = data.data.frameworks.find((f) => f.id === framework) ?? data.data.frameworks[0];

  return (
    <div className="flex flex-col gap-4 border-t border-border pt-5">
      <div>
        <h3 className="text-sm font-semibold">Compliance evidence</h3>
        <p className="max-w-3xl text-[13px] leading-relaxed text-muted">{data.data.disclaimer}</p>
      </div>
      <div className="flex flex-wrap items-center gap-2">
        <div className="flex overflow-hidden rounded-lg border border-control text-sm" role="tablist" aria-label="Framework">
          {data.data.frameworks.map((f) => (
            <button
              key={f.id}
              type="button"
              role="tab"
              aria-selected={f.id === framework}
              onClick={() => setFramework(f.id)}
              className={`h-8 px-3 font-medium transition-colors ${f.id === framework ? "bg-surface text-fg" : "text-muted hover:text-fg"}`}
            >
              {SHORT[f.id]}
            </button>
          ))}
        </div>
        <select aria-label="Period" value={days} onChange={(e) => setDays(Number(e.target.value))} className="h-8 rounded-lg border border-control bg-bg px-2 text-sm outline-none focus:border-accent">
          <option value={30}>The last 30 days</option>
          <option value={90}>The last 90 days</option>
          <option value={365}>The last year</option>
        </select>
        <a href={evidenceApi.exportUrl(chosen.id, days)} download className="ml-auto flex h-8 items-center rounded-lg bg-accent px-3 text-sm font-semibold text-accent-ink hover:bg-accent-strong">
          Download the {SHORT[chosen.id]} pack
        </a>
      </div>
      <p className="text-[13px] text-subtle">{chosen.name}</p>
      <ul className="flex flex-col overflow-hidden rounded-lg border border-border text-sm">
        {chosen.requirements.map((r) => (
          <li key={r.article} className="grid gap-x-4 gap-y-1 border-t border-border/70 px-4 py-3 first:border-t-0 md:grid-cols-[130px_minmax(0,1fr)_150px]">
            <span className="font-medium">{r.article}</span>
            <span className="flex min-w-0 flex-col gap-0.5">
              <span>{r.title}</span>
              {r.evidence.length > 0 && <span className="text-[13px] text-muted">{r.evidence.join(" · ")}</span>}
              {r.note && <span className="text-[13px] text-subtle">Not covered: {r.note}</span>}
            </span>
            <span className={COVERAGE[r.coverage].tone}>{COVERAGE[r.coverage].label}</span>
          </li>
        ))}
      </ul>
    </div>
  );
}
