"use client";

import { useQuery } from "@tanstack/react-query";
import { useMemo, useState } from "react";

import { ChevronDownIcon, ChevronIcon } from "@/components/icons";
import { KindIcon } from "@/components/manager/kind-icons";
import { kindResource } from "@/components/security/shared";
import { CoverageFacts, CoverageLabel } from "@/components/shared/coverage";
import { ProductLink } from "@/components/shared/product-link";
import { EmptyState, ErrorState, SkeletonRows } from "@/components/states";
import { api, type WorkloadCoverage } from "@/lib/api";
import { mapUrl } from "@/lib/map/links";
import { MTLS, TRAFFIC } from "@/lib/network";

const SYSTEM = new Set(["kube-system", "kube-public", "kube-node-lease", "local-path-storage"]);
const key = (w: WorkloadCoverage) => `${w.kind}/${w.namespace}/${w.name}`;
const isOpen = (w: WorkloadCoverage) => TRAFFIC[w.ingress.state].tone === "warning" || TRAFFIC[w.egress.state].tone === "warning";

/** Which workloads network policies and Istio's mutual TLS cover, as of the last scan. */
export function NetworkView({ cluster }: { cluster: string }) {
  const data = useQuery({ queryKey: ["security-network", cluster], queryFn: () => api.securityNetwork(cluster) });
  const [namespace, setNamespace] = useState("");
  const [openOnly, setOpenOnly] = useState(false);
  const [system, setSystem] = useState(false);
  const [expanded, setExpanded] = useState<string | null>(null);
  const all = useMemo(() => (data.data?.workloads ?? []).filter((w) => system || !SYSTEM.has(w.namespace)), [data.data, system]);
  const namespaces = useMemo(() => [...new Set(all.map((w) => w.namespace))].sort(), [all]);

  if (data.isPending) return <SkeletonRows rows={6} />;
  if (data.error) return <ErrorState title="The network view did not load" error={data.error} onRetry={() => data.refetch()} />;
  const { summary } = data.data;
  if (!summary) return <EmptyState title="Not in This Scan" text="The last scan was made before KubeiQ read network policies. Scan again to see them" />;

  const shown = all.filter((w) => (!namespace || w.namespace === namespace) && (!openOnly || isOpen(w)));
  const count = (test: (w: WorkloadCoverage) => boolean) => all.filter(test).length;
  const facts: [string, number, string][] = [
    ["Open to all incoming", count((w) => TRAFFIC[w.ingress.state].tone === "warning"), "text-warning"],
    ["Open to all outgoing", count((w) => TRAFFIC[w.egress.state].tone === "warning"), "text-warning"],
    ...(summary.istio ? ([["Accept plain text", count((w) => (w.mtls ? MTLS[w.mtls.state].tone === "warning" : false)), "text-warning"]] as [string, number, string][]) : []),
    ["Not known", count((w) => w.ingress.state === "unknown" || w.egress.state === "unknown"), "text-muted"],
  ];
  const columns = summary.istio
    ? "md:grid-cols-[minmax(0,1.4fr)_minmax(0,0.8fr)_130px_130px_130px]"
    : "md:grid-cols-[minmax(0,1.4fr)_minmax(0,0.8fr)_130px_130px]";

  return (
    <div className="flex flex-col gap-4">
      <div className="flex flex-wrap items-baseline gap-x-8 gap-y-2">
        {facts.map(([label, n, tone]) => (
          <span key={label} className="text-sm text-muted">
            <span className={`text-xl font-semibold tabular-nums ${n ? tone : "text-fg"}`}>{n}</span> {label.toLowerCase()}
          </span>
        ))}
        <span className="text-sm text-subtle">of {all.length} workloads</span>
      </div>

      {(summary.enforcement_note || summary.missing.length > 0) && (
        <div className="flex flex-col gap-1 rounded-lg bg-surface px-4 py-3 text-sm text-muted">
          {summary.enforcement_note && <p className={summary.enforcement === "not_enforced" ? "text-warning" : ""}>{summary.enforcement_note}</p>}
          {summary.missing.map((m) => (
            <p key={m}>{m}</p>
          ))}
        </div>
      )}

      <div className="flex flex-wrap items-center gap-2">
        <select
          aria-label="Namespace"
          value={namespace}
          onChange={(e) => setNamespace(e.target.value)}
          className="h-8 rounded-lg border border-control bg-bg px-2 text-sm focus:border-accent"
        >
          <option value="">All namespaces</option>
          {namespaces.map((n) => (
            <option key={n}>{n}</option>
          ))}
        </select>
        <label className="flex items-center gap-2 text-sm text-muted">
          <input type="checkbox" checked={openOnly} onChange={(e) => setOpenOnly(e.target.checked)} className="accent-accent" />
          Only open ones
        </label>
        <ProductLink href={mapUrl({ cluster, namespace, select: null, q: "", problems: false, expand: false, group: null, network: true })} className="text-sm text-accent hover:underline">
          Show on the Map
        </ProductLink>
        <label className="ml-auto flex items-center gap-2 text-sm text-muted">
          <input type="checkbox" checked={system} onChange={(e) => setSystem(e.target.checked)} className="accent-accent" />
          Show Kubernetes&apos; own
        </label>
      </div>

      <section className="overflow-hidden rounded-lg border border-border">
        <div className={`hidden gap-3 border-b border-border px-4 py-2 text-xs font-medium text-subtle md:grid ${columns}`}>
          <span className="pl-6">Workload</span>
          <span>Namespace</span>
          <span>Incoming</span>
          <span>Outgoing</span>
          {summary.istio && <span>Mutual TLS</span>}
        </div>
        {shown.length === 0 && <p className="px-4 py-6 text-sm text-muted">{all.length === 0 ? "No workloads were found" : "Nothing matches these filters"}</p>}
        <ul>
          {shown.map((w) => {
            const open = expanded === key(w);
            return (
              <li key={key(w)} className="border-t border-border/70 first:border-t-0">
                <button
                  type="button"
                  aria-expanded={open}
                  onClick={() => setExpanded(open ? null : key(w))}
                  className={`grid w-full grid-cols-2 items-center gap-x-3 gap-y-1 px-4 py-2.5 text-left text-sm hover:bg-surface ${columns}`}
                >
                  <span className="col-span-2 flex min-w-0 items-center gap-2 md:col-span-1">
                    {open ? <ChevronDownIcon className="shrink-0 text-subtle" /> : <ChevronIcon className="shrink-0 text-subtle" />}
                    <KindIcon resource={kindResource(w.kind)} width={14} height={14} className="shrink-0 text-subtle" />
                    <span className="truncate font-medium">{w.name}</span>
                    <span className="truncate text-subtle md:hidden">{w.namespace}</span>
                  </span>
                  <span className="hidden truncate text-muted md:block">{w.namespace}</span>
                  <span className="flex items-center gap-1.5 pl-6 md:pl-0">
                    <span className="text-xs text-subtle md:hidden">In</span>
                    <CoverageLabel {...TRAFFIC[w.ingress.state]} />
                  </span>
                  <span className="flex items-center gap-1.5">
                    <span className="text-xs text-subtle md:hidden">Out</span>
                    <CoverageLabel {...TRAFFIC[w.egress.state]} />
                  </span>
                  {w.mtls && (
                    <span className="flex items-center gap-1.5 pl-6 md:pl-0">
                      <span className="text-xs text-subtle md:hidden">mTLS</span>
                      <CoverageLabel {...MTLS[w.mtls.state]} />
                    </span>
                  )}
                </button>
                {open && (
                  <div className="border-t border-border/70 bg-surface/50 px-4 py-4 md:pl-10">
                    <CoverageFacts workload={w} />
                  </div>
                )}
              </li>
            );
          })}
        </ul>
      </section>
    </div>
  );
}
