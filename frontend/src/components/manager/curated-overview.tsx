import Link from "next/link";

import { StatusPill } from "@/components/manager/columns";
import { age } from "@/components/manager/kinds";
import type { CuratedView } from "@/lib/api";

const STATE = {
  ok: { dot: "bg-healthy", label: "text-fg" },
  bad: { dot: "bg-danger", label: "text-fg" },
  waiting: { dot: "bg-subtle", label: "text-muted" },
} as const;

function relatedHref(cluster: string, o: CuratedView["related"][number]): string {
  const q = new URLSearchParams({
    cluster,
    namespace: o.namespace ?? "",
    kind: `${o.group || "core"}/${o.version}/${o.resource}`,
    name: o.name,
  });
  if (o.namespace) q.set("in", o.namespace);
  return `/manager?${q}`;
}

/** What KubeiQ knows about a popular custom resource: its state in plain words, the facts that
 *  matter, what each condition means and the objects it depends on (ADR 0058). */
export function CuratedOverview({ cluster, view }: { cluster: string; view: CuratedView }) {
  return (
    <>
      <section className="flex flex-col gap-2">
        <div>
          <StatusPill text={view.status} tone={view.tone} />
        </div>
        <p className="max-w-[70ch] text-sm leading-relaxed">{view.summary}</p>
      </section>

      {view.facts.length > 0 && (
        <div className="flex flex-col divide-y divide-border">
          {view.facts.map((f) => (
            <div key={f.label} className="grid grid-cols-[140px_minmax(0,1fr)] gap-4 py-2 text-sm">
              <span className="text-subtle">{f.label}</span>
              <span className="min-w-0 break-words">{f.value}</span>
            </div>
          ))}
        </div>
      )}

      {view.related.length > 0 && (
        <section className="flex flex-col gap-2">
          <h3 className="text-sm font-medium text-muted">Related</h3>
          <div className="flex flex-col divide-y divide-border rounded-md border border-border">
            {view.related.map((o) => (
              <Link
                key={`${o.label}/${o.resource}/${o.namespace}/${o.name}`}
                href={relatedHref(cluster, o)}
                className="flex items-center justify-between gap-3 px-4 py-2.5 text-sm hover:bg-surface-2"
              >
                <span className="text-subtle">{o.label}</span>
                <span className="min-w-0 truncate font-medium text-accent">{o.name}</span>
              </Link>
            ))}
          </div>
        </section>
      )}

      {view.conditions.length > 0 && (
        <section className="flex flex-col gap-2">
          <h3 className="text-sm font-medium text-muted">Conditions</h3>
          <div className="flex flex-col divide-y divide-border rounded-md border border-border">
            {view.conditions.map((c) => (
              <div key={c.type} className="flex flex-col gap-1 px-4 py-2.5 text-sm">
                <span className="flex items-center justify-between gap-3">
                  <span className="flex min-w-0 items-center gap-2">
                    <span aria-hidden className={`h-1.5 w-1.5 shrink-0 rounded-full ${STATE[c.state].dot}`} />
                    <span className={`truncate font-medium ${STATE[c.state].label}`}>{c.type}</span>
                  </span>
                  {c.since && <span className="shrink-0 text-xs text-subtle">for {age(c.since)}</span>}
                </span>
                <span className="text-muted">{c.text}</span>
                {c.message && c.state !== "ok" && <span className="break-words text-xs text-subtle">{c.message}</span>}
              </div>
            ))}
          </div>
        </section>
      )}
    </>
  );
}
