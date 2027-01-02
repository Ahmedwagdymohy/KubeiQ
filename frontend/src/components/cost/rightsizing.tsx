"use client";

import { useQuery } from "@tanstack/react-query";
import { useState } from "react";

import { Ledger, ReviewDialog } from "@/components/cost/apply";
import { objectHref } from "@/components/cost/overview";
import { Card, Figure, measured, money, Sure, TD, TH } from "@/components/cost/shared";
import { ChevronIcon } from "@/components/icons";
import { secondaryButton } from "@/components/settings/fields";
import { ProductLink } from "@/components/shared/product-link";
import { EmptyState, ErrorState, SkeletonRows } from "@/components/states";
import { Terminal } from "@/components/ui";
import { useAccess } from "@/hooks/use-access";
import { api, type Recommendation, type SizingAmount } from "@/lib/api";

/** Quantities as people type them in a manifest: 250m, 1.5, 512Mi, 2Gi. */
const cpu = (n: number) => (n < 1 ? `${Math.round(n * 1000)}m` : `${Math.round(n * 100) / 100}`);
const memory = (n: number) => (n >= 2 ** 30 && n % 2 ** 30 === 0 ? `${n / 2 ** 30}Gi` : `${Math.round(n / 2 ** 20)}Mi`);

function Change({ amount, format }: { amount: SizingAmount; format: (n: number) => string }) {
  if (amount.recommended === null) return <span className="text-subtle">Keep {amount.request === null ? "as is" : format(amount.request)}</span>;
  const up = amount.request !== null && amount.recommended > amount.request;
  return (
    <span className="whitespace-nowrap font-mono text-[13px]">
      <span className="text-muted">{amount.request === null ? "not set" : format(amount.request)}</span>
      <span className="px-1.5 text-subtle">to</span>
      <span className={`font-semibold ${up ? "text-warning" : "text-fg"}`}>{format(amount.recommended)}</span>
    </span>
  );
}

/** The command that sets what is recommended. Complete: nothing to fill in. */
function command(r: Recommendation): string {
  const requests = [r.cpu.recommended !== null && `cpu=${cpu(r.cpu.recommended)}`, r.memory.recommended !== null && `memory=${memory(r.memory.recommended)}`].filter(Boolean);
  const limits = [
    r.cpu.recommended_limit !== null && `cpu=${cpu(r.cpu.recommended_limit)}`,
    r.memory.recommended_limit !== null && `memory=${memory(r.memory.recommended_limit)}`,
  ].filter(Boolean);
  return [
    `kubectl -n ${r.namespace} set resources ${r.kind.toLowerCase()} ${r.name} -c ${r.container}`,
    requests.length ? `--requests=${requests.join(",")}` : "",
    limits.length ? `--limits=${limits.join(",")}` : "",
  ]
    .filter(Boolean)
    .join(" ");
}

function Measured({ label, amount, format, percentile }: { label: string; amount: SizingAmount; format: (n: number) => string; percentile: boolean }) {
  const cells: [string, number | null][] = [
    ["Requested", amount.request],
    ["Limit", amount.limit],
    ["Uses now", amount.now],
    ["Average", amount.mean],
    [percentile ? "95% of the time below" : "Highest seen", percentile ? amount.p95 : amount.peak],
    ...(percentile ? ([["Highest seen", amount.peak]] as [string, number | null][]) : []),
  ];
  return (
    <div className="flex flex-col gap-1.5">
      <h4 className="text-xs font-medium text-subtle">{label}</h4>
      <dl className="grid grid-cols-[auto_1fr] gap-x-6 gap-y-1 text-sm">
        {cells.map(([name, value]) => (
          <div key={name} className="contents">
            <dt className="text-muted">{name}</dt>
            <dd className="font-mono text-[13px]">{value === null ? "None" : format(value)}</dd>
          </div>
        ))}
      </dl>
    </div>
  );
}

function Row({ r, currency, cluster, onReview }: { r: Recommendation; currency: string; cluster: string; onReview: () => void }) {
  const [open, setOpen] = useState(false);
  const mayFix = useAccess().can("fix", cluster, r.namespace) && r.applicable;
  const mayApply = mayFix && !r.blocked;
  const href = objectHref(cluster, r.kind, r.namespace, r.name);
  return (
    <>
      <tr className={`cursor-pointer transition-colors hover:bg-surface ${open ? "" : "border-b border-border last:border-0"}`} onClick={() => setOpen(!open)}>
        <td className={TD}>
          <button type="button" aria-expanded={open} className="flex items-start gap-2 text-left">
            <ChevronIcon className={`mt-1 shrink-0 text-subtle transition-transform ${open ? "rotate-90" : ""}`} />
            <span className="flex flex-col gap-0.5">
              <span className="font-mono text-[13px]">
                {r.name}
                <span className="text-subtle"> / {r.container}</span>
              </span>
              <span className="text-xs text-subtle">
                {r.kind} in {r.namespace}, {r.pods} {r.pods === 1 ? "pod" : "pods"}
              </span>
            </span>
          </button>
        </td>
        <td className={TD}>
          <Change amount={r.cpu} format={cpu} />
        </td>
        <td className={TD}>
          <Change amount={r.memory} format={memory} />
        </td>
        <td className={`${TD} whitespace-nowrap tabular-nums`}>
          {r.monthly > 0 ? (
            <span className="font-semibold">{money(r.monthly, currency)} less</span>
          ) : r.monthly < 0 ? (
            <span className="text-warning">{money(-r.monthly, currency)} more</span>
          ) : (
            <span className="text-subtle">No change</span>
          )}
        </td>
        <td className={TD}>
          <span className="flex flex-col gap-0.5">
            <Sure confidence={r.confidence} />
            {r.notes.length > 0 && (
              <span className="text-xs text-subtle">
                {r.notes.length} {r.notes.length === 1 ? "thing" : "things"} to check
              </span>
            )}
          </span>
        </td>
      </tr>
      {open && (
        <tr className="border-b border-border last:border-0">
          <td colSpan={5} className="px-3 pb-5 pl-9 pt-1">
            <div className="flex flex-col gap-4">
              {r.notes.length > 0 && (
                <ul className="flex flex-col gap-1.5 rounded-lg bg-surface p-3 text-sm">
                  {r.notes.map((n) => (
                    <li key={n.kind}>{n.text}.</li>
                  ))}
                </ul>
              )}
              <div className="grid gap-6 sm:grid-cols-2">
                <Measured label="CPU of the busiest pod" amount={r.cpu} format={cpu} percentile />
                <Measured label="Memory of the busiest pod" amount={r.memory} format={memory} percentile={false} />
              </div>
              <p className="text-sm text-muted">
                From {r.source}: {measured(r.hours)}
                {r.samples > 1 ? `, ${r.samples} measurements` : ""}. CPU follows the level it stays under 95% of the time. Memory is the highest seen plus 15%, never less.
              </p>
              {r.applicable && <Terminal commands={[command(r)]} />}
              <div className="flex flex-wrap items-center gap-x-4 gap-y-2 text-sm">
                {mayApply && (
                  <button type="button" onClick={onReview} className={secondaryButton}>
                    Review and Apply
                  </button>
                )}
                {mayFix && r.blocked && <span className="basis-full text-muted">{r.blocked}. You can still apply the command above yourself.</span>}
                <span className="text-subtle">{r.needs_restart || !r.applicable ? "The pods start again with the new values." : "Changing requests starts the pods again, one at a time."}</span>
                {href && (
                  <ProductLink href={href} plain="" className="font-medium text-accent hover:underline">
                    Open in Cluster Manager
                  </ProductLink>
                )}
              </div>
            </div>
          </td>
        </tr>
      )}
    </>
  );
}

/** The request each container should have, the most money first, each with what was measured. */
export function RightSizingView({ cluster }: { cluster: string }) {
  const [reviewing, setReviewing] = useState<Recommendation | null>(null);
  const sizing = useQuery({ queryKey: ["cost-rightsizing", cluster], queryFn: () => api.costRightSizing(cluster), staleTime: 30_000 });
  if (sizing.isPending) return <SkeletonRows rows={8} />;
  if (sizing.isError) return <ErrorState title="KubeiQ could not work out the recommendations" error={sizing.error} onRetry={() => sizing.refetch()} />;
  const s = sizing.data;
  if (!s.metrics) {
    return <EmptyState title="Nothing Measures This Cluster" text="Right-sizing needs to know what containers use. Install metrics-server in the cluster and KubeiQ starts measuring." />;
  }
  if (s.recommendations.length === 0) {
    return (
      <div className="flex flex-col gap-6">
        <EmptyState title="Requests Fit What Is Used" text={`No container is far from what it uses, from ${measured(s.measured_hours)} of measurements.`} />
        <Ledger cluster={cluster} />
      </div>
    );
  }
  const raise = s.recommendations.filter((r) => r.direction !== "lower").length;
  return (
    <div className="flex flex-col gap-6">
      <div className="grid gap-4 sm:grid-cols-3">
        <Card title="Lowering would free a month">
          <Figure>{money(s.lower_monthly, s.currency)}</Figure>
          <p className="text-sm text-muted">An estimate. The bill falls when the freed nodes are removed.</p>
        </Card>
        <Card title="Need more than they request">
          <Figure>{raise}</Figure>
          <p className="text-sm text-muted">{raise ? `Killed for memory, held back on CPU, or with no request. About ${money(s.raise_monthly, s.currency)} more a month.` : "No container is short of memory or CPU."}</p>
        </Card>
        <Card title="Measured for">
          <Figure>{measured(s.measured_hours)}</Figure>
          <p className="text-sm text-muted">{s.measured_hours < 168 ? "Recommendations get surer as KubeiQ measures a full week." : `From ${s.source}.`}</p>
        </Card>
      </div>
      <div className="overflow-x-auto rounded-lg border border-border">
        <table className="w-full min-w-[760px] border-collapse">
          <thead>
            <tr className="border-b border-border">
              <th className={TH}>Container</th>
              <th className={TH}>CPU request</th>
              <th className={TH}>Memory request</th>
              <th className={TH}>A month</th>
              <th className={TH}>How sure</th>
            </tr>
          </thead>
          <tbody>
            {s.recommendations.map((r) => (
              <Row key={r.id} r={r} currency={s.currency} cluster={cluster} onReview={() => setReviewing(r)} />
            ))}
          </tbody>
        </table>
      </div>
      <Ledger cluster={cluster} />
      {reviewing && <ReviewDialog cluster={cluster} rec={reviewing} onClose={() => setReviewing(null)} />}
    </div>
  );
}
