"use client";

import { useState } from "react";

import { NewTag, SeverityPill, targetLabel } from "@/components/security/shared";
import { TimeAgo } from "@/components/ui";
import type { SecurityChanges, SecurityFinding } from "@/lib/api";

const plural = (n: number, one: string, more = `${one}s`) => `${n} ${n === 1 ? one : more}`;

/** New and fixed since the scan before. What could not be compared is said, never counted. */
export function Changes({ changes, onOpen, onTab }: { changes: SecurityChanges; onOpen: (f: SecurityFinding) => void; onTab: (hash: string) => void }) {
  const [all, setAll] = useState(false);
  const fixed = all ? changes.fixed : changes.fixed.slice(0, 5);
  const nothing = changes.findings + changes.vulnerabilities + changes.fixed_total === 0;
  return (
    <section className="flex flex-col rounded-lg border border-border">
      <div className="flex flex-wrap items-baseline justify-between gap-x-4 gap-y-1 px-4 py-3">
        <h2 className="font-semibold">Since the Last Scan</h2>
        {changes.since && (
          <span className="text-xs text-subtle">
            Compared with the scan <TimeAgo value={changes.since} />
          </span>
        )}
      </div>
      <div className="flex flex-col gap-4 border-t border-border px-4 py-4 text-sm">
        {changes.state === "first" ? (
          <p className="text-muted">This was the first scan. From the next one on, what is new and what is fixed shows here</p>
        ) : (
          <>
            {changes.state === "compared" && (
              <p className="flex flex-wrap gap-x-5 gap-y-1">
                {nothing && <span className="text-muted">Nothing new and nothing fixed</span>}
                {changes.findings > 0 && (
                  <button type="button" onClick={() => onTab("new")} className="font-medium hover:text-accent">
                    {plural(changes.findings, "new finding")}
                  </button>
                )}
                {changes.vulnerabilities > 0 && (
                  <button type="button" onClick={() => onTab("new-vulnerabilities")} className="font-medium hover:text-accent">
                    {plural(changes.vulnerabilities, "new vulnerability", "new vulnerabilities")}
                  </button>
                )}
                {changes.critical > 0 && <span className="text-danger">{changes.critical} of them critical</span>}
                {changes.fixed_total > 0 && <span className="text-healthy">{changes.fixed_total} fixed or gone</span>}
              </p>
            )}
            <div className="grid gap-x-8 gap-y-4 empty:hidden lg:grid-cols-2">
              {changes.top.length > 0 && (
                <ul className="flex min-w-0 flex-col gap-1">
                  {changes.top.map((f) => (
                    <li key={f.key}>
                      <button type="button" onClick={() => onOpen(f)} className="flex w-full items-center gap-2 rounded-md py-1 text-left hover:text-accent">
                        <NewTag />
                        <SeverityPill severity={f.severity} />
                        <span className="min-w-0 truncate">
                          {f.title} <span className="text-subtle">{targetLabel(f.target)}</span>
                        </span>
                      </button>
                    </li>
                  ))}
                </ul>
              )}
              {fixed.length > 0 && (
                <ul className="flex min-w-0 flex-col gap-1">
                  {fixed.map((f, i) => (
                    <li key={i} className="flex items-center gap-2 py-1 text-muted">
                      <span className="inline-flex h-5 shrink-0 items-center rounded bg-surface-2 px-1.5 text-xs font-semibold text-healthy">Fixed</span>
                      <span className="min-w-0 truncate">
                        {f.title} <span className="text-subtle">{targetLabel(f.target)}</span>
                      </span>
                    </li>
                  ))}
                  {changes.fixed.length > 5 && (
                    <li>
                      <button type="button" onClick={() => setAll(!all)} className="text-accent hover:underline">
                        {all ? "Show Fewer" : `Show ${changes.fixed.length}`}
                      </button>
                      {all && changes.fixed_total > changes.fixed.length && <span className="ml-2 text-subtle">of {changes.fixed_total}</span>}
                    </li>
                  )}
                </ul>
              )}
            </div>
          </>
        )}
        {changes.notes.length > 0 && (
          <ul className="flex flex-col gap-0.5 text-[13px] text-subtle">
            {changes.notes.map((n) => (
              <li key={n}>{n}</li>
            ))}
          </ul>
        )}
      </div>
    </section>
  );
}
