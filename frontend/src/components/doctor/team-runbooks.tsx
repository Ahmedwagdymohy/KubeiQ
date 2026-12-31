"use client";

import { useState } from "react";

import { RunbookText } from "@/components/shared/runbook-text";
import { TimeAgo } from "@/components/ui";
import type { RunbookShown } from "@/lib/api";

const LONG = 900; // characters shown before "Show all"

function One({ runbook, cluster, only }: { runbook: RunbookShown; cluster: string; only: boolean }) {
  const long = runbook.body.length > LONG;
  const [open, setOpen] = useState(!long);
  return (
    <article className="flex flex-col gap-3 rounded-lg border border-border bg-surface px-4 py-3.5">
      <header className="flex flex-wrap items-baseline justify-between gap-x-4 gap-y-1">
        <h4 className="font-semibold text-fg">{runbook.title}</h4>
        <span className="text-[13px] text-subtle">
          For {runbook.matched.includes("=") ? "alerts with" : ""} <span className="font-mono text-xs">{runbook.matched}</span> · edited by {runbook.updated_by}{" "}
          <TimeAgo value={runbook.updated_at} />
        </span>
      </header>
      <div className={open ? "" : "relative max-h-40 overflow-hidden"}>
        <RunbookText body={runbook.body} cluster={cluster} />
        {!open && <div aria-hidden className="pointer-events-none absolute inset-x-0 bottom-0 h-12 bg-gradient-to-t from-surface to-transparent" />}
      </div>
      {long && (
        <button type="button" onClick={() => setOpen((v) => !v)} aria-expanded={open} className="self-start text-sm font-medium text-accent hover:underline">
          {open ? "Show less" : only ? "Show the whole runbook" : "Show all of it"}
        </button>
      )}
    </article>
  );
}

/** The team's own steps for this kind of problem, written by an admin in Settings. */
export function TeamRunbooks({ runbooks, cluster }: { runbooks?: RunbookShown[]; cluster: string }) {
  if (!runbooks?.length) return null;
  return (
    <section className="flex flex-col gap-2">
      <h3 className="text-sm font-medium text-muted">{runbooks.length === 1 ? "Your team's runbook" : "Your team's runbooks"}</h3>
      {runbooks.map((r) => (
        <One key={r.id} runbook={r} cluster={cluster} only={runbooks.length === 1} />
      ))}
    </section>
  );
}
