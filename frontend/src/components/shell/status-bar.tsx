"use client";

import { useQuery } from "@tanstack/react-query";
import Link from "next/link";
import { useEffect, useRef, useState, type ReactNode } from "react";

import { CheckIcon, ChevronDownIcon, PlusIcon } from "@/components/icons";
import { LabelList } from "@/components/settings/cluster-labels";
import { clusterHint, useIsMac } from "@/components/shell/shortcuts";
import { Skeleton } from "@/components/states";
import { useAccess } from "@/hooks/use-access";
import { useClusterHealth } from "@/hooks/use-cluster-health";
import { useMe } from "@/hooks/use-me";
import { useProducts } from "@/hooks/use-products";
import { useWorkspace } from "@/hooks/use-workspace";
import { api, type Cluster, type ClusterSummary, type Gauge } from "@/lib/api";
import { byTone, clusterTone, TONE_DOT, type Tone } from "@/lib/clusters";
import { resolveCluster, setClusterScope, useClusterScope } from "@/lib/scope";
import { bytes, cores, DEFAULT_THRESHOLDS, percent, USAGE_BAR, usageTone, type Thresholds } from "@/lib/usage";

/** The connection, one of the two facts the bar states. Never "Healthy": that is about workloads. */
type Connection = "connected" | "checking" | "no-access" | "unreachable";
const CONNECTION: Record<Connection, { label: string; className: string }> = {
  connected: { label: "Connected", className: "text-muted" },
  checking: { label: "Checking", className: "text-subtle" },
  "no-access": { label: "No access", className: "text-warning" },
  unreachable: { label: "Unreachable", className: "text-danger" },
};
const FROM_TONE: Record<Tone, Connection> = { ok: "connected", checking: "checking", "no-access": "no-access", offline: "unreachable" };

/** The freshest answer wins: the summary probes the cluster again, the list may be minutes old. */
function connectionOf(cluster: Cluster, summary: ClusterSummary | undefined): Connection {
  if (summary?.health === "offline") return "unreachable";
  if (summary?.health === "no-access") return "no-access";
  return summary ? "connected" : FROM_TONE[clusterTone(cluster)];
}

/** The cluster in scope and the clusters in order (working first), shared by the shortcuts. */
export function useScopedClusters() {
  const clusters = useQuery({ queryKey: ["clusters"], queryFn: api.clusters });
  const id = resolveCluster(clusters.data, useClusterScope());
  const ordered = byTone(clusters.data ?? []);
  return { clusters, ordered, current: clusters.data?.find((c) => c.id === id) ?? null };
}

const BAR = "flex h-10 shrink-0 items-center gap-4 border-b border-border px-3 text-[13px] sm:px-4";
const retry = "shrink-0 font-medium text-accent underline-offset-2 hover:underline";

/**
 * A slim row under the top bar for the cluster in scope. It states two separate facts: the
 * connection ("Connected", "Unreachable", "No access", with a link to the fix) and the health of
 * the workloads ("9 failing", which opens Cluster Doctor). Then version, nodes, namespaces and
 * usage when metrics-server is there. Narrow screens keep the switcher and the two facts.
 */
export function StatusBar() {
  const { clusters, current, ordered } = useScopedClusters();
  const admin = useMe().data?.role === "admin";
  const workspace = useWorkspace();
  const access = useAccess();
  const products = useProducts();
  const summary = useQuery({
    queryKey: ["cluster-summary", current?.id],
    queryFn: () => api.clusterSummary(current!.id),
    enabled: Boolean(current),
    refetchInterval: 30_000,
  });
  const s = summary.data;
  const connection = current ? connectionOf(current, s) : "checking";
  const health = useClusterHealth(current?.id, null, connection === "connected");

  if (!current) {
    if (clusters.isPending)
      return (
        <div role="status" aria-label="Loading clusters" className={BAR}>
          <Skeleton className="h-3 w-40" />
        </div>
      );
    if (clusters.isError)
      return (
        <div role="alert" className={BAR}>
          <span className="truncate text-danger">Your clusters did not load</span>
          <button type="button" onClick={() => clusters.refetch()} className={retry}>
            Try Again
          </button>
        </div>
      );
    // No cluster yet: the page says how to connect one.
    return null;
  }

  const state = CONNECTION[connection];
  const fixHref = (connection === "no-access" || connection === "unreachable") && admin ? "/settings#clusters" : null;
  const why = s?.reason ?? current.status?.error ?? undefined;
  const doctor = `/doctor?cluster=${encodeURIComponent(current.id)}`;
  const h = health.data;
  const mayInvestigate = products.has("doctor") && access.somewhere("investigate", current.id);

  return (
    <div className={BAR}>
      <ClusterSwitcher current={current} ordered={ordered} />
      {fixHref ? (
        <Link href={fixHref} title={why} className={`shrink-0 font-medium underline-offset-2 hover:underline ${state.className}`}>
          {state.label}
        </Link>
      ) : (
        <span title={connection === "connected" ? undefined : why} className={`shrink-0 ${connection === "connected" ? "" : "font-medium"} ${state.className}`}>
          {state.label}
        </span>
      )}
      {connection === "connected" &&
        (h ? (
          <span className="flex shrink-0 items-center gap-2 font-medium">
            {h.failing > 0 && (
              <Problem href={mayInvestigate ? doctor : null} title={`${h.failing} of ${plural(h.total, "workload")} failing`} className="text-danger">
                {h.failing} failing
              </Problem>
            )}
            {h.degraded > 0 && (
              <Problem href={mayInvestigate ? doctor : null} title={`${h.degraded} of ${plural(h.total, "workload")} degraded`} className="text-warning">
                {h.degraded} degraded
              </Problem>
            )}
            {h.failing + h.degraded === 0 &&
              (h.total === 0 ? <span className="font-normal text-muted">No workloads</span> : <span className="text-healthy" title={`${plural(h.total, "workload")} checked`}>All healthy</span>)}
          </span>
        ) : health.isError ? (
          <span className="flex shrink-0 items-center gap-2">
            <span className="text-muted">Workload health did not load</span>
            <button type="button" onClick={() => health.refetch()} className={retry}>
              Try Again
            </button>
          </span>
        ) : (
          <span role="status" aria-label="Checking workloads">
            <Skeleton className="h-3 w-16" />
          </span>
        ))}
      {!s && summary.isError && (
        <span role="alert" className="flex min-w-0 items-center gap-2">
          <span className="truncate text-muted">Cluster details did not load</span>
          <button type="button" onClick={() => summary.refetch()} className={retry}>
            Try Again
          </button>
        </span>
      )}
      {!s && summary.isPending && connection === "connected" && (
        <span role="status" aria-label="Reading cluster details" className="hidden md:block">
          <Skeleton className="h-3 w-56" />
        </span>
      )}
      {s && (
        // One line high and wrapping: a detail that does not fit drops out whole, before the cluster's
        // name is cut. The empty first item lets even the first detail wrap away.
        <div className="-ml-4 hidden h-5 min-w-0 flex-1 flex-wrap content-start gap-x-4 overflow-hidden leading-5 text-muted md:flex">
          <span aria-hidden="true" className="h-5" />
          {s.version && <span className="shrink-0">Kubernetes {s.version}</span>}
          {s.nodes !== null && (
            <span className={`shrink-0 ${s.nodes_ready !== s.nodes ? "text-warning" : ""}`}>
              {s.nodes_ready !== s.nodes ? `${s.nodes_ready} of ${s.nodes} nodes ready` : plural(s.nodes, "node")}
            </span>
          )}
          {s.namespaces !== null && <span className="shrink-0">{plural(s.namespaces, "namespace")}</span>}
          {s.pods !== null && s.pods_running !== null && (
            <span className="shrink-0">
              {s.pods_running} of {plural(s.pods, "pod")} running
            </span>
          )}
        </div>
      )}
      {s?.cpu && s.memory && current.settings?.metrics !== false && workspace.show_usage && (
        <div className="ml-auto hidden shrink-0 items-center gap-4 lg:flex">
          <UsageBar
            label="CPU"
            gauge={s.cpu}
            detail={`${cores(s.cpu.used)} of ${cores(s.cpu.capacity)} cores`}
            thresholds={current.settings?.cpu}
          />
          <UsageBar
            label="Memory"
            gauge={s.memory}
            detail={`${bytes(s.memory.used)} of ${bytes(s.memory.capacity)}`}
            thresholds={current.settings?.memory}
          />
        </div>
      )}
    </div>
  );
}

function plural(n: number, word: string) {
  return `${n} ${n === 1 ? word : `${word}s`}`;
}

export function UsageBar({
  label,
  gauge,
  detail,
  thresholds = DEFAULT_THRESHOLDS,
}: {
  label: string;
  gauge: Gauge;
  detail: string;
  thresholds?: Thresholds;
}) {
  const value = percent(gauge);
  return (
    <span className="flex items-center gap-2" title={`${label}: ${detail}`}>
      <span className="text-subtle">{label}</span>
      <span
        role="meter"
        aria-label={label}
        aria-valuenow={Math.round(value)}
        aria-valuemin={0}
        aria-valuemax={100}
        className="h-1.5 w-16 overflow-hidden rounded-full bg-surface-2"
      >
        <span className={`block h-full rounded-full ${USAGE_BAR[usageTone(value, thresholds)]}`} style={{ width: `${Math.min(100, value)}%` }} />
      </span>
      <span className="w-9 tabular-nums text-muted">{Math.round(value)}%</span>
    </span>
  );
}

const REASON: Record<string, string> = {
  checking: "Checking",
  "no-access": "No access",
  offline: "Unreachable",
};

/** Every cluster with its status and version; broken ones last with why; Add a cluster. */
export function ClusterSwitcher({
  current,
  ordered,
  wide = false,
}: {
  current: Cluster;
  ordered: Cluster[];
  wide?: boolean;
}) {
  const [open, setOpen] = useState(false);
  const ref = useRef<HTMLDivElement>(null);
  const admin = useMe().data?.role === "admin";
  const mac = useIsMac();

  useEffect(() => {
    if (!open) return;
    const close = (event: MouseEvent) => {
      if (!ref.current?.contains(event.target as Node)) setOpen(false);
    };
    document.addEventListener("mousedown", close);
    return () => document.removeEventListener("mousedown", close);
  }, [open]);

  const tone = clusterTone(current);
  return (
    <div
      ref={ref}
      className={`relative ${wide ? "w-full" : "min-w-20"}`}
      onKeyDown={(event) => {
        // Escape closes the list only, not the menu or dialog it may sit in.
        if (event.key !== "Escape" || !open) return;
        event.stopPropagation();
        setOpen(false);
        ref.current?.querySelector("button")?.focus();
      }}
    >
      <button
        type="button"
        aria-haspopup="listbox"
        aria-expanded={open}
        onClick={() => setOpen((v) => !v)}
        className={`flex h-7 min-w-0 items-center gap-2 rounded-md px-2 transition-colors hover:bg-surface-2 ${
          wide ? "h-11 w-full border border-control" : "-ml-2 max-w-[min(420px,calc(100%+8px))]"
        }`}
      >
        <span className="sr-only">Cluster:</span>
        <span aria-hidden="true" className={`h-1.5 w-1.5 shrink-0 rounded-full ${TONE_DOT[tone]}`} />
        <span className="truncate font-mono text-[13px] font-medium text-fg">{current.name}</span>
        {!wide && (
          <span className="hidden xl:flex">
            <LabelList labels={current.labels} max={2} />
          </span>
        )}
        <ChevronDownIcon width={14} height={14} className="shrink-0 text-subtle" />
      </button>
      {open && (
        <div className="absolute left-0 top-full z-40 mt-1 flex w-[320px] max-w-[calc(100vw-24px)] flex-col rounded-lg border border-border bg-bg p-1 text-sm shadow-overlay">
          <ul role="listbox" aria-label="Clusters" className="flex max-h-[60vh] flex-col overflow-y-auto">
            {ordered.map((c, i) => {
              const t = clusterTone(c);
              const selected = c.id === current.id;
              return (
                <li key={c.id}>
                  <button
                    type="button"
                    role="option"
                    aria-selected={selected}
                    onClick={() => {
                      setClusterScope(c.id);
                      setOpen(false);
                    }}
                    className="flex w-full items-center gap-2.5 rounded-md px-2.5 py-2 text-left transition-colors hover:bg-surface-2"
                  >
                    <span className={`h-1.5 w-1.5 shrink-0 rounded-full ${TONE_DOT[t]}`} />
                    <span className="flex min-w-0 flex-1 flex-col">
                      <span className="flex min-w-0 items-center gap-2">
                        <span className="truncate font-mono text-[13px] text-fg">{c.name}</span>
                        <LabelList labels={c.labels} max={2} />
                      </span>
                      <span className={`truncate text-xs ${t === "ok" ? "text-subtle" : t === "offline" ? "text-danger" : "text-warning"}`}>
                        {t === "ok" ? `Kubernetes ${c.status?.version ?? ""}` : (c.status?.error ?? REASON[t])}
                      </span>
                    </span>
                    {selected ? (
                      <CheckIcon width={14} height={14} className="shrink-0 text-accent" />
                    ) : (
                      i < 9 && <kbd className="shrink-0 font-sans text-[11px] text-subtle">{clusterHint(mac, i + 1)}</kbd>
                    )}
                  </button>
                </li>
              );
            })}
          </ul>
          {admin && (
            <Link
              href="/settings#clusters"
              onClick={() => setOpen(false)}
              className="mt-1 flex items-center gap-2 border-t border-border px-2.5 pb-1.5 pt-2.5 text-muted transition-colors hover:text-fg"
            >
              <PlusIcon width={14} height={14} />
              Add a cluster
            </Link>
          )}
        </div>
      )}
    </div>
  );
}

/** How many workloads have a problem. Opens Cluster Doctor for those who may use it. */
function Problem({ href, title, className, children }: { href: string | null; title: string; className: string; children: ReactNode }) {
  if (!href)
    return (
      <span title={title} className={className}>
        {children}
      </span>
    );
  return (
    <Link href={href} title={`${title}. Open Cluster Doctor`} className={`${className} underline-offset-2 hover:underline`}>
      {children}
    </Link>
  );
}
