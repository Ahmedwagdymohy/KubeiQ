"use client";

import { useQuery } from "@tanstack/react-query";
import Link from "next/link";
import { useState } from "react";

import { ChevronDownIcon, ChevronIcon } from "@/components/icons";
import { NamespacePicker } from "@/components/manager/namespace-picker";
import { ProductLink } from "@/components/shared/product-link";
import { useScopedClusters } from "@/components/shell/status-bar";
import { EmptyState, ErrorState, Skeleton, SkeletonRows } from "@/components/states";
import { PageHeader } from "@/components/ui";
import { useAccess } from "@/hooks/use-access";
import { useMe } from "@/hooks/use-me";
import { useProducts } from "@/hooks/use-products";
import { api, type NodeLoad, type PodDot } from "@/lib/api";
import { bytes, cores, DEFAULT_THRESHOLDS, USAGE_BAR, usageTone } from "@/lib/usage";

/** A pod square says its status by shape as well as colour: filled, hollow, diamond, small dot. */
const DOT: Record<PodDot["tone"], string> = {
  ok: "rounded-[3px] bg-healthy",
  warning: "rounded-[3px] border-2 border-warning",
  bad: "rotate-45 scale-[0.8] rounded-[2px] bg-danger",
  done: "scale-50 rounded-full bg-subtle",
};
const LEGEND: [PodDot["tone"], string][] = [["ok", "Running"], ["warning", "Starting or not ready"], ["bad", "Failing"], ["done", "Completed"]];

/** "Starting" is a pod on a node that is not running yet; "not scheduled" is a pod with no node. */
function podStatus(pod: PodDot): string {
  if (pod.tone === "done") return "Completed";
  if (pod.tone === "ok") return "Running";
  if (pod.phase === "Pending") return "Starting";
  if (pod.tone === "warning") return "Not ready";
  return pod.phase === "Running" ? "Failing" : pod.phase;
}

const takesPods = (n: NodeLoad) => n.ready && !n.unschedulable && !n.taints.some((t) => t.endsWith("NoSchedule"));
type Sort = "pods" | "cpu" | "memory" | "name";

function share(used: number | null, requested: number, capacity: number) {
  return capacity ? (100 * (used ?? requested)) / capacity : 0;
}

/**
 * How pods spread across nodes: a balance score, a bar per node against its allocatable pods with
 * the average marked, node cards with usage, and nodes that look like they could go.
 */
export function PodDistribution() {
  const { current, clusters } = useScopedClusters();
  const admin = useMe().data?.role === "admin";
  const cluster = current?.id ?? null;
  const [namespace, setNamespace] = useState("");
  const [text, setText] = useState("");
  const [sort, setSort] = useState<Sort>("pods");
  const [open, setOpen] = useState<Set<string>>(new Set());
  const { can } = useAccess();
  const doctor = useProducts().has("doctor");
  const namespaces = useQuery({ queryKey: ["namespaces", cluster], queryFn: () => api.namespaces(cluster!), enabled: Boolean(cluster) });
  const data = useQuery({
    queryKey: ["distribution", cluster, namespace],
    queryFn: () => api.distribution(cluster!, namespace || null),
    enabled: Boolean(cluster),
    refetchInterval: 30_000,
  });
  const d = data.data;
  const q = text.trim().toLowerCase();
  const nodes = (d?.nodes ?? [])
    .filter((n) => !q || n.name.toLowerCase().includes(q) || n.pods.some((p) => p.name.toLowerCase().includes(q)))
    .sort((a, b) =>
      sort === "name"
        ? a.name.localeCompare(b.name)
        : sort === "cpu"
          ? share(b.cpu_used, b.cpu_requested, b.cpu_capacity) - share(a.cpu_used, a.cpu_requested, a.cpu_capacity)
          : sort === "memory"
            ? share(b.memory_used, b.memory_requested, b.memory_capacity) - share(a.memory_used, a.memory_requested, a.memory_capacity)
            : b.pods.length - a.pods.length,
    );
  const most = Math.max(1, ...nodes.map((n) => Math.max(n.pods.length, n.pods_capacity)));
  const candidates = (d?.nodes ?? []).filter((n) => n.candidate);
  // Balance compares nodes that take new pods, so it needs at least two of them.
  const comparable = (d?.nodes ?? []).filter(takesPods).length;
  const toggle = (name: string) => {
    const next = new Set(open);
    if (next.has(name)) next.delete(name);
    else next.add(name);
    setOpen(next);
  };

  return (
    <div className="flex flex-col gap-6 p-4 sm:p-6">
      <PageHeader title="Pod Distribution" subline="How pods spread over the nodes of this cluster" />
      <div className="-mx-4 flex flex-wrap items-center gap-2 border-y border-border px-4 py-1.5 sm:-mx-6 sm:px-6">
        <NamespacePicker value={namespace} namespaces={namespaces.data ?? []} allowAll disabled={!cluster} onChange={setNamespace} />
        <input
          type="search"
          value={text}
          onChange={(e) => setText(e.target.value)}
          placeholder="Find a node or pod"
          aria-label="Find a node or pod"
          className="h-8 w-52 rounded-lg border border-control bg-bg px-2.5 text-sm transition-colors placeholder:text-subtle focus:border-accent"
        />
        <select aria-label="Sort nodes" value={sort} onChange={(e) => setSort(e.target.value as Sort)} className="h-8 rounded-lg border border-control bg-bg px-2 text-sm transition-colors focus:border-accent">
          <option value="pods">Sort by pods</option>
          <option value="cpu">Sort by CPU</option>
          <option value="memory">Sort by memory</option>
          <option value="name">Sort by name</option>
        </select>
      </div>

      {!cluster ? (
        clusters.isPending ? (
          <SkeletonRows rows={6} />
        ) : clusters.isError ? (
          <ErrorState title="The clusters did not load" error={clusters.error} onRetry={() => clusters.refetch()} />
        ) : (
          <EmptyState
            title="No Cluster to Show"
            text={admin ? "Connect a cluster to see how its pods spread over its nodes" : "Ask an admin to add a cluster to one of your projects"}
            action={
              admin && (
                <Link href="/settings#clusters" className="inline-flex h-9 items-center rounded-lg bg-accent px-4 text-sm font-semibold text-accent-ink hover:bg-accent-strong">
                  Connect a Cluster
                </Link>
              )
            }
          />
        )
      ) : !d ? (
        data.isError ? (
          <ErrorState title="The nodes and pods did not load" error={data.error} onRetry={() => data.refetch()} />
        ) : (
          <div className="flex flex-col gap-6">
            <div className="grid gap-4 sm:grid-cols-3">
              {[0, 1, 2].map((i) => (
                <Skeleton key={i} className="h-24 w-full rounded-lg" />
              ))}
            </div>
            <SkeletonRows rows={6} />
          </div>
        )
      ) : null}
      {d && data.isError && (
        <p role="alert" className="text-sm text-danger">
          Could not refresh: {data.error.message}
        </p>
      )}

      {d && (
        <>
          <div className="grid gap-4 sm:grid-cols-3">
            <Card title="Balance">
              {comparable < 2 ? (
                <>
                  <span className="text-base font-medium">{d.nodes.length === 1 ? "One node; balance applies from two" : comparable === 1 ? "One node takes new pods; balance applies from two" : "No node takes new pods"}</span>
                  <span className="text-xs text-subtle">Balance compares how many pods each node runs</span>
                </>
              ) : (
                <>
                  <span className="flex items-baseline gap-2">
                    <span className="text-3xl font-semibold tabular-nums">{d.score}</span>
                    <span className={d.score >= 80 ? "text-healthy" : d.score >= 50 ? "text-warning" : "text-danger"}>{d.verdict}</span>
                  </span>
                  <span className="text-xs text-subtle">Out of 100: how evenly pods spread over the nodes that take new pods</span>
                </>
              )}
            </Card>
            <Card title="Average">
              <span className="text-3xl font-semibold tabular-nums">{d.average}</span>
              <span className="text-xs text-subtle">pods per schedulable node{namespace ? `, in ${namespace}` : ""}</span>
            </Card>
            <Card title="Issues">
              {d.issues.length === 0 ? (
                <span className="text-sm text-muted">Every node is ready and takes pods, and every pod is scheduled</span>
              ) : (
                <ul className="flex flex-col gap-1 text-sm text-warning">
                  {d.issues.map((i) => (
                    <li key={i}>{i}</li>
                  ))}
                </ul>
              )}
            </Card>
          </div>

          <section className="flex flex-col rounded-lg border border-border">
            <div className="flex flex-wrap items-center justify-between gap-x-4 gap-y-2 px-4 py-3">
              <h2 className="font-semibold">Pods per Node</h2>
              <span className="flex flex-wrap items-center gap-x-3 gap-y-1 text-xs text-subtle">
                {LEGEND.map(([tone, label]) => (
                  <span key={tone} className="flex items-center gap-1.5">
                    <span aria-hidden className={`h-2.5 w-2.5 ${DOT[tone]}`} />
                    {label}
                  </span>
                ))}
                <span className="flex items-center gap-1.5">
                  <span aria-hidden className="h-3 w-px bg-fg" /> Average
                </span>
              </span>
            </div>
            <ul className="flex flex-col border-t border-border">
              {nodes.map((n) => (
                <li key={n.name} className="border-t border-border/70 first:border-t-0">
                  <button type="button" onClick={() => toggle(n.name)} aria-expanded={open.has(n.name)} className="grid w-full grid-cols-[16px_minmax(120px,220px)_minmax(0,1fr)_80px] items-center gap-3 px-4 py-2.5 text-left text-sm hover:bg-surface">
                    {open.has(n.name) ? <ChevronDownIcon width={14} height={14} className="text-subtle" /> : <ChevronIcon width={14} height={14} className="text-subtle" />}
                    <span className="truncate font-mono text-[13px]">{n.name}</span>
                    <span className="relative h-2.5 rounded-full bg-surface-2" title={`${n.pods.length} of ${n.pods_capacity} pods`}>
                      <span className="absolute inset-y-0 left-0 rounded-full bg-accent" style={{ width: `${(100 * n.pods.length) / most}%` }} />
                      <span className="absolute -top-1 h-[18px] w-px bg-fg" style={{ left: `${(100 * d.average) / most}%` }} aria-hidden="true" />
                    </span>
                    <span className="text-right tabular-nums text-muted">
                      {n.pods.length} / {n.pods_capacity}
                    </span>
                  </button>
                  {open.has(n.name) && (
                    <div className="flex flex-wrap gap-1 px-4 pb-3 pl-11">
                      {n.pods.map((p) => (
                        <ProductLink
                          plain="flex h-4 w-4 items-center justify-center"
                          key={`${p.namespace}/${p.name}`}
                          href={`/manager?${new URLSearchParams({ cluster: cluster ?? "", namespace: p.namespace, name: p.name, in: p.namespace })}`}
                          className="flex h-4 w-4 items-center justify-center rounded-[3px] hover:bg-surface-2"
                        >
                          <span
                            role="img"
                            title={`${p.namespace}/${p.name} · ${podStatus(p)}`}
                            aria-label={`${p.namespace}/${p.name}, ${podStatus(p)}`}
                            className={`h-3 w-3 ${DOT[p.tone]}`}
                          />
                        </ProductLink>
                      ))}
                      {n.pods.length === 0 && <span className="text-sm text-muted">No pods</span>}
                    </div>
                  )}
                </li>
              ))}
              {nodes.length === 0 && <li className="px-4 py-6 text-sm text-muted">{q ? `No node or pod matches "${text.trim()}"` : "This cluster has no nodes"}</li>}
            </ul>
          </section>

          {d.pending.length > 0 && cluster && (
            <section className="flex flex-col gap-2 rounded-lg border border-border p-4">
              <h2 className="font-semibold">Not Scheduled</h2>
              <p className="text-sm text-muted">No node has taken these pods yet{doctor && ". Cluster Doctor explains why (resources, taints, affinity, volumes)"}</p>
              <ul className="flex flex-col">
                {d.pending.map((p) => (
                  <li key={`${p.namespace}/${p.name}`} className="flex items-center gap-3 border-t border-border/70 py-2 text-sm first:border-t-0">
                    <span aria-hidden className="h-2 w-2 rounded-[2px] bg-warning" />
                    <ProductLink
                      plain="min-w-0 flex-1 truncate font-mono text-[13px]"
                      href={`/manager?${new URLSearchParams({ cluster, namespace: p.namespace, name: p.name, in: p.namespace })}`}
                      className="min-w-0 flex-1 truncate font-mono text-[13px] hover:underline"
                    >
                      {p.namespace}/{p.name}
                    </ProductLink>
                    {can("investigate", cluster, p.namespace) && (
                      <ProductLink
                        href={`/doctor?${new URLSearchParams({ cluster, namespace: p.namespace, focus: `Pod/${p.namespace}/${p.name}` })}`}
                        className="text-sm font-medium text-accent hover:underline"
                      >
                        Investigate
                      </ProductLink>
                    )}
                  </li>
                ))}
              </ul>
            </section>
          )}

          <div className="grid gap-4 md:grid-cols-2 2xl:grid-cols-3">
            {nodes.map((n) => (
              <NodeCard key={n.name} node={n} metrics={d.metrics} />
            ))}
          </div>

          <section className="flex flex-col gap-2 rounded-lg border border-border p-4">
            <h2 className="font-semibold">Scale-Down Candidates</h2>
            {namespace ? (
              <p className="text-sm text-muted">Shown for all namespaces only, since every pod counts</p>
            ) : candidates.length === 0 ? (
              <p className="text-sm text-muted">None. Every worker node runs enough pods, or is tainted, cordoned or not ready</p>
            ) : (
              <ul className="flex flex-col gap-2">
                {candidates.map((n) => (
                  <li key={n.name} className="text-sm">
                    <span className="font-mono text-[13px] font-medium">{n.name}</span>
                    <p className="text-muted">{n.candidate}</p>
                  </li>
                ))}
              </ul>
            )}
          </section>
        </>
      )}
    </div>
  );
}

function Card({ title, children }: { title: string; children: React.ReactNode }) {
  return (
    <div className="flex flex-col gap-1.5 rounded-lg border border-border p-4">
      <span className="text-sm font-medium text-muted">{title}</span>
      {children}
    </div>
  );
}

function Ring({ value, max }: { value: number; max: number }) {
  const r = 22;
  const c = 2 * Math.PI * r;
  const part = max ? Math.min(1, value / max) : 0;
  return (
    <svg viewBox="0 0 56 56" width="56" height="56" role="img" aria-label={`${value} of ${max} pods`}>
      <circle cx="28" cy="28" r={r} fill="none" stroke="var(--surface-2)" strokeWidth="6" />
      <circle
        cx="28"
        cy="28"
        r={r}
        fill="none"
        stroke="var(--accent)"
        strokeWidth="6"
        strokeLinecap="round"
        strokeDasharray={`${part * c} ${c}`}
        transform="rotate(-90 28 28)"
      />
      <text x="28" y="32" textAnchor="middle" fontSize="12" fontWeight="600" fill="var(--text)">
        {value}
      </text>
    </svg>
  );
}

function Bar({ label, used, requested, capacity, format }: { label: string; used: number | null; requested: number; capacity: number; format: (n: number) => string }) {
  const value = used ?? requested;
  const pct = capacity ? (100 * value) / capacity : 0;
  return (
    <div className="grid grid-cols-[60px_minmax(0,1fr)_auto] items-center gap-2 text-xs" title={`${format(value)} of ${format(capacity)}${used === null ? " requested" : ""}`}>
      <span className="text-muted">{label}</span>
      <span className="h-1.5 overflow-hidden rounded-full bg-surface-2">
        <span className={`block h-full rounded-full ${USAGE_BAR[usageTone(pct, DEFAULT_THRESHOLDS)]}`} style={{ width: `${Math.min(100, pct)}%` }} />
      </span>
      <span className="tabular-nums text-muted">
        {format(value)} / {format(capacity)}
        {used === null ? " req" : ""}
      </span>
    </div>
  );
}

function NodeCard({ node, metrics }: { node: NodeLoad; metrics: boolean }) {
  return (
    <section className="flex flex-col gap-3 rounded-lg border border-border p-4">
      <div className="flex items-center gap-3">
        <Ring value={node.pods.length} max={node.pods_capacity} />
        <div className="flex min-w-0 flex-1 flex-col gap-1">
          <span className="truncate font-mono text-[13px] font-medium">{node.name}</span>
          <span className="flex flex-wrap gap-1.5 text-xs">
            <span className={node.ready ? "text-healthy" : "text-danger"}>{node.ready ? "Ready" : "Not ready"}</span>
            {node.unschedulable && <span className="text-warning">Cordoned</span>}
            <span className="text-subtle">{node.roles.join(", ")}</span>
          </span>
          <span className="text-xs text-muted">
            {node.running} running · {node.pending} starting · {node.failed} failed
          </span>
        </div>
      </div>
      <Bar label="CPU" used={metrics ? node.cpu_used : null} requested={node.cpu_requested} capacity={node.cpu_capacity} format={cores} />
      <Bar label="Memory" used={metrics ? node.memory_used : null} requested={node.memory_requested} capacity={node.memory_capacity} format={bytes} />
      {node.taints.length > 0 && (
        <p className="truncate font-mono text-[11px] text-subtle" title={node.taints.join("\n")}>
          {node.taints.join(", ")}
        </p>
      )}
      {node.candidate && <p className="text-xs text-accent">Could be removed</p>}
    </section>
  );
}
