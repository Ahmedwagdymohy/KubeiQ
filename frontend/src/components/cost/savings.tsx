"use client";

import { useQuery } from "@tanstack/react-query";
import { useState } from "react";

import { objectHref } from "@/components/cost/overview";
import { BasisTag, Card, Figure, measured, money, share, Sure } from "@/components/cost/shared";
import { ChevronIcon } from "@/components/icons";
import { ProductLink } from "@/components/shared/product-link";
import { EmptyState, ErrorState, SkeletonRows } from "@/components/states";
import { Terminal } from "@/components/ui";
import { goToHash } from "@/hooks/use-hash";
import { api, type CostConfidence, type CostSavings, type WasteFinding, type WasteType } from "@/lib/api";

const TYPES: [WasteType, string][] = [
  ["idle_workload", "Idle workloads"],
  ["abandoned_namespace", "Abandoned namespaces"],
  ["over_requested", "Requests far above use"],
  ["never_ready", "Never became ready"],
  ["empty_node", "Empty nodes"],
  ["unattached_volume", "Volumes nothing claims"],
  ["unused_claim", "Claims no pod mounts"],
  ["idle_load_balancer", "Load balancers with nothing behind"],
  ["zero_replicas", "Scaled to zero"],
];

const SURE: Record<CostConfidence, string> = { high: "Certain", medium: "Likely", low: "Not sure yet" };

function where(f: WasteFinding): string {
  if (f.kind === "Namespace") return "Namespace";
  return f.namespace ? `${f.kind} in ${f.namespace}` : f.kind;
}

function Finding({ finding: f, currency, cluster }: { finding: WasteFinding; currency: string; cluster: string }) {
  const [open, setOpen] = useState(false);
  const href = objectHref(cluster, f.kind, f.namespace, f.name);
  return (
    <li className="border-b border-border last:border-0">
      <button type="button" onClick={() => setOpen(!open)} aria-expanded={open} className="flex w-full items-start gap-3 px-4 py-3 text-left transition-colors hover:bg-surface">
        <ChevronIcon className={`mt-1 shrink-0 text-subtle transition-transform ${open ? "rotate-90" : ""}`} />
        <span className="flex min-w-0 flex-1 flex-col gap-0.5">
          <span className="font-medium">{f.title}</span>
          <span className="text-sm text-muted">{f.cause}</span>
          <span className="text-xs text-subtle">{where(f)}</span>
        </span>
        <span className="flex shrink-0 flex-col items-end gap-1">
          <span className="font-semibold tabular-nums">{f.monthly > 0 ? `${money(f.monthly, currency)} a month` : "No cost itself"}</span>
          <Sure confidence={f.confidence} label={SURE[f.confidence]} />
        </span>
      </button>
      {open && (
        <div className="flex flex-col gap-4 px-4 pb-4 pl-11 pt-1">
          <div className="flex flex-col gap-1.5">
            <h4 className="text-xs font-medium text-subtle">What KubeiQ saw</h4>
            <ul className="flex flex-col gap-1 text-sm">
              {f.evidence.map((line) => (
                <li key={line}>{line}</li>
              ))}
            </ul>
          </div>
          <div className="flex flex-col gap-1.5">
            <h4 className="text-xs font-medium text-subtle">What to do</h4>
            <p className="text-sm">{f.action}.</p>
            {f.check && (
              <>
                <p className="text-xs text-subtle">Look first. This changes nothing:</p>
                <Terminal commands={[f.check]} />
              </>
            )}
            {f.command && !f.destructive && <Terminal commands={[f.command]} />}
            {f.command && f.destructive && (
              <details className="text-sm">
                <summary className="cursor-pointer font-medium text-muted hover:text-fg">Then, if nothing needs it</summary>
                <div className="mt-2 flex flex-col gap-1.5">
                  <p className="text-xs text-subtle">This stops or deletes it. KubeiQ does not run it for you.</p>
                  <Terminal commands={[f.command]} />
                </div>
              </details>
            )}
          </div>
          <div className="flex flex-wrap items-center gap-x-4 gap-y-2 text-sm">
            {f.type === "over_requested" && (
              <button type="button" onClick={() => goToHash("rightsizing")} className="font-medium text-accent hover:underline">
                See the recommended requests
              </button>
            )}
            {href && (
              <ProductLink href={href} plain="" className="font-medium text-accent hover:underline">
                Open in Cluster Manager
              </ProductLink>
            )}
            {f.monthly > 0 && (
              <span className="flex items-center gap-2 text-subtle">
                Priced by <BasisTag basis={f.basis} />
              </span>
            )}
          </div>
        </div>
      )}
    </li>
  );
}

function Summary({ s }: { s: CostSavings }) {
  const parts = TYPES.filter(([type]) => (s.by_type[type] ?? 0) > 0).sort((a, b) => (s.by_type[b[0]] ?? 0) - (s.by_type[a[0]] ?? 0));
  return (
    <div className="grid gap-4 lg:grid-cols-[minmax(0,1fr)_minmax(0,2fr)]">
      <Card title="Could be saved a month">
        <Figure>{money(s.possible_monthly, s.currency)}</Figure>
        <p className="text-sm text-muted">
          {s.whole && s.monthly > 0 ? `${share(s.possible_monthly / s.monthly)} of the ${money(s.monthly, s.currency)} this cluster costs. ` : ""}
          An estimate from {measured(s.measured_hours)} of measurements, at the prices in Prices.
        </p>
      </Card>
      <Card title="Where it is">
        {parts.length === 0 ? (
          <p className="text-sm text-muted">Nothing found that costs money.</p>
        ) : (
          <ul className="flex flex-col gap-2">
            {parts.map(([type, label]) => (
              <li key={type} className="flex items-baseline justify-between gap-3 text-sm">
                <span>{label}</span>
                <span className="font-semibold tabular-nums">{money(s.by_type[type] ?? 0, s.currency)}</span>
              </li>
            ))}
          </ul>
        )}
      </Card>
    </div>
  );
}

/** Waste, the most money first: each finding opens to what was seen and the command that ends it. */
export function SavingsView({ cluster }: { cluster: string }) {
  const savings = useQuery({ queryKey: ["cost-savings", cluster], queryFn: () => api.costSavings(cluster), staleTime: 30_000 });
  if (savings.isPending) return <SkeletonRows rows={8} />;
  if (savings.isError) return <ErrorState title="KubeiQ could not look for savings" error={savings.error} onRetry={() => savings.refetch()} />;
  const s = savings.data;
  return (
    <div className="flex flex-col gap-6">
      <Summary s={s} />
      {s.findings.length === 0 ? (
        <EmptyState title="No Waste Found" text="Every workload is busy, every volume is mounted and every load balancer has something behind it." />
      ) : (
        <section className="flex flex-col gap-3">
          <h2 className="font-semibold">
            {s.findings.length} {s.findings.length === 1 ? "Finding" : "Findings"}
          </h2>
          <ul className="overflow-hidden rounded-lg border border-border">
            {s.findings.map((f) => (
              <Finding key={f.id} finding={f} currency={s.currency} cluster={cluster} />
            ))}
          </ul>
        </section>
      )}
      <ul className="flex flex-col gap-1 text-sm text-subtle">
        {s.notes.map((note) => (
          <li key={note}>{note}.</li>
        ))}
        {!s.whole && <li>You see the namespaces of your projects. Nodes and volumes without a namespace are not in this list.</li>}
      </ul>
    </div>
  );
}
