"use client";

import { useQuery } from "@tanstack/react-query";
import Link from "next/link";
import { useState } from "react";

import { Modal } from "@/components/dialog";
import { KindIcon } from "@/components/manager/kind-icons";
import { CardGrid } from "@/components/overview/card-grid";
import type { ClusterHealth } from "@/components/overview/use-fleet";
import { LabelChip, LabelList } from "@/components/settings/cluster-labels";
import { METHOD_LABEL } from "@/components/settings/cluster-dialog";
import { secondaryButton } from "@/components/settings/fields";
import { ProductLink } from "@/components/shared/product-link";
import { Sparkline } from "@/components/sparkline";
import { ErrorState, SkeletonRows } from "@/components/states";
import { Dot, Terminal, TimeAgo } from "@/components/ui";
import { useAccess } from "@/hooks/use-access";
import { useMe } from "@/hooks/use-me";
import { useProducts } from "@/hooks/use-products";
import { useWorkspace } from "@/hooks/use-workspace";
import { api, type ClusterSummary, type Gauge, type Thresholds } from "@/lib/api";
import { brokenObject, investigateHref, managerHref } from "@/lib/fleet";
import { moveCard, placeCards, savedFrom, type CardSpec, type SavedCard } from "@/lib/overview-layout";
import { bytes, cores, DEFAULT_THRESHOLDS, percent, USAGE_BAR, usageTone } from "@/lib/usage";

export type CardSize = "glance" | "standard" | "detailed" | "full";
/** "custom" is the order the user put the cards in. */
export type CardSort = "name" | "health" | "cpu" | "memory" | "custom";
/** The user's order of the cluster cards, and the widths they chose at each size. */
export type ClusterLayout = { clusters?: SavedCard[]; widths?: Partial<Record<CardSize, Record<string, number>>> };
export const SIZES: [CardSize, string][] = [
  ["glance", "Glance"],
  ["standard", "Standard"],
  ["detailed", "Detailed"],
  ["full", "Full"],
];

type Verdict = { label: string; tone: string; text: string };

/**
 * One line for a card: the connection when it is the problem ("Unreachable", "No access"),
 * otherwise the health of the workloads. A cluster is never "Healthy" just for being reachable.
 */
function verdict(h: ClusterHealth): Verdict | null {
  if (h.state === "offline") return { label: "Unreachable", tone: "critical", text: "text-danger" };
  if (h.state === "no-access") return { label: "No access", tone: "warning", text: "text-warning" };
  if (h.state === "error") return { label: "Health unknown", tone: "info", text: "text-muted" };
  if (h.state !== "ready") return null;
  const { failing, degraded } = h.counts;
  if (failing) return { label: degraded ? `${failing} failing, ${degraded} degraded` : `${failing} failing`, tone: "critical", text: "text-danger" };
  if (degraded) return { label: `${degraded} degraded`, tone: "warning", text: "text-warning" };
  if (h.total === 0) return { label: "No workloads", tone: "info", text: "text-muted" };
  return { label: "All healthy", tone: "healthy", text: "text-healthy" };
}

/** Sort by health: clusters KubeiQ cannot check first, then the most failing. */
function urgency(h: ClusterHealth): number {
  if (h.state === "offline") return -3e6;
  if (h.state === "no-access" || h.state === "error") return -2e6;
  return -(h.counts.failing * 1000 + h.counts.degraded);
}
/** What a size looks like before the user changes it: columns on small screens, then widths of twelve. */
const PRESET: Record<CardSize, { grid: string } & Omit<CardSpec, "id">> = {
  glance: { grid: "sm:grid-cols-2 lg:grid-cols-3", span: 4, wide: 3, min: 3 },
  standard: { grid: "md:grid-cols-2", span: 6, wide: 4, min: 4 },
  detailed: { grid: "lg:grid-cols-2", span: 6, min: 4 },
  full: { grid: "", span: 6, min: 4 },
};

function useSummary(id: string, enabled: boolean) {
  return useQuery({
    queryKey: ["cluster-summary", id],
    queryFn: () => api.clusterSummary(id),
    enabled,
    refetchInterval: 30_000,
  });
}

/**
 * The fleet as cards: one per cluster, at the size the user picked, filtered by labels (cards
 * that do not match dim, so the fleet stays in view) and sorted by name, health or usage, or in
 * the user's own order and widths.
 */
export function ClusterCards({
  health,
  size,
  sort,
  labels,
  layout,
  editing,
  onLayout,
}: {
  health: ClusterHealth[];
  size: CardSize;
  sort: CardSort;
  labels: string[];
  layout: ClusterLayout;
  editing: boolean;
  onLayout: (layout: ClusterLayout) => void;
}) {
  const [open, setOpen] = useState<ClusterHealth | null>(null);
  const summaries = useQuery({
    queryKey: ["cluster-summaries", health.map((h) => h.cluster.id).join(",")],
    queryFn: () => Promise.all(health.map((h) => api.clusterSummary(h.cluster.id).catch(() => null))),
    enabled: (sort === "cpu" || sort === "memory") && health.length > 0,
    refetchInterval: 60_000,
  });
  const byId = new Map(health.map((h, i) => [h.cluster.id, summaries.data?.[i] ?? null]));
  const key = (h: ClusterHealth) => {
    const s = byId.get(h.cluster.id);
    if (sort === "health") return urgency(h);
    if (sort === "cpu") return -(s?.cpu ? percent(s.cpu) : -1);
    if (sort === "memory") return -(s?.memory ? percent(s.memory) : -1);
    return 0;
  };
  const ordered = [...health].sort((a, b) => key(a) - key(b) || a.cluster.name.localeCompare(b.cluster.name));
  const { grid, ...preset } = PRESET[size];
  const specs = ordered.map((h): CardSpec => ({ id: h.cluster.id, ...preset }));
  const widths = layout.widths?.[size];
  // Placed again with the widths, which every order keeps.
  const inOrder = sort === "custom" ? placeCards(specs, layout.clusters) : specs;
  const placed = placeCards(specs, inOrder.map(({ id }) => ({ id, w: widths?.[id] })));
  const byCluster = new Map(health.map((h) => [h.cluster.id, h]));
  const resize = (id: string, w: number | null) => {
    const next = { ...widths };
    if (w === null) delete next[id];
    else next[id] = w;
    onLayout({ ...layout, widths: { ...layout.widths, [size]: next } });
  };
  const matches = (h: ClusterHealth) =>
    labels.length === 0 || labels.every((l) => h.cluster.labels?.some((c) => c.name === l));

  return (
    <>
      <CardGrid
        className={grid}
        editing={editing}
        cards={placed.map((card) => {
          const h = byCluster.get(card.id)!;
          return {
            ...card,
            label: h.cluster.name,
            node: <ClusterCard health={h} size={size} dim={!matches(h)} onOpen={() => setOpen(h)} />,
          };
        })}
        onMove={(id, to) =>
          onLayout({ ...layout, clusters: savedFrom(moveCard(inOrder, id, to), layout.clusters) })
        }
        onResize={resize}
      />
      {open && (
        <Modal title={open.cluster.name} description={`${METHOD_LABEL[open.cluster.method]} · ${open.cluster.status?.version ?? ""}`} onClose={() => setOpen(null)} wide>
          <div className="p-5">
            <CardBody health={open} size="full" large />
          </div>
        </Modal>
      )}
    </>
  );
}

function ClusterCard({ health, size, dim, onOpen }: { health: ClusterHealth; size: CardSize; dim: boolean; onOpen: () => void }) {
  const { cluster } = health;
  const state = verdict(health);
  return (
    <section
      className={`flex flex-1 flex-col gap-4 rounded-lg border border-border bg-bg p-4 transition-opacity ${dim ? "opacity-40" : ""}`}
      aria-label={cluster.name}
    >
      <header className="flex items-start gap-3">
        <span className="mt-1.5">
          <Dot tone={state?.tone ?? "info"} pulse={!state} label={state?.label ?? "Checking"} />
        </span>
        <div className="flex min-w-0 flex-1 flex-col gap-1">
          <button type="button" onClick={onOpen} className="min-w-0 truncate text-left font-mono text-[14px] font-medium hover:underline">
            {cluster.name}
          </button>
          <span className="text-xs text-subtle">
            {[cluster.status?.version && `Kubernetes ${cluster.status.version}`, METHOD_LABEL[cluster.method]]
              .filter(Boolean)
              .join(" · ")}
          </span>
          {size !== "glance" && <LabelList labels={cluster.labels} max={4} />}
        </div>
        {state && <span className={`shrink-0 text-sm font-medium ${state.text}`}>{state.label}</span>}
      </header>
      <CardBody health={health} size={size} />
      <button type="button" onClick={onOpen} className="self-start text-sm font-medium text-muted transition-colors hover:text-fg">
        Open
      </button>
    </section>
  );
}

function CardBody({ health, size, large = false }: { health: ClusterHealth; size: CardSize; large?: boolean }) {
  const { cluster } = health;
  const admin = useMe().data?.role === "admin";
  const workspace = useWorkspace();
  const summary = useSummary(cluster.id, true);
  const s = summary.data;
  const detailed = size === "detailed" || size === "full";
  const access = useAccess();
  // The warnings below come from Cluster Manager.
  const manager = useProducts().has("manager");
  const usage = useQuery({
    queryKey: ["usage", cluster.id, 24],
    queryFn: () => api.usage(cluster.id, 24),
    enabled: detailed && Boolean(s?.nodes !== null && s?.health !== "offline"),
    refetchInterval: 60_000,
  });
  const events = useQuery({
    queryKey: ["feed", cluster.id, "warnings", 5],
    queryFn: () => api.feed(cluster.id, { warnings: true, limit: 5 }),
    enabled: size === "full" && manager && s?.health !== "offline" && s?.health !== "no-access",
    refetchInterval: 30_000,
  });
  if (!s)
    return summary.isError ? (
      <ErrorState title="This cluster's details did not load" error={summary.error} onRetry={() => summary.refetch()} className="!py-6" />
    ) : (
      <SkeletonRows rows={3} />
    );

  if (s.health === "offline" || s.health === "no-access")
    return (
      <div className="flex flex-col gap-2 rounded-md bg-surface p-3 text-sm">
        <p className="break-words text-muted">{s.reason ?? (s.health === "offline" ? "Cluster unreachable" : "KubeiQ cannot read this cluster")}</p>
        {admin && (
          <Link href="/settings#clusters" className="self-start font-medium text-accent hover:underline">
            Fix in Settings
          </Link>
        )}
      </div>
    );

  const metricsOff = cluster.settings?.metrics === false || !workspace.show_usage;
  const thresholds = cluster.settings ?? { cpu: DEFAULT_THRESHOLDS, memory: DEFAULT_THRESHOLDS };
  const attention = health.workloads;

  return (
    <div className="flex flex-col gap-4">
      <dl className={`grid gap-3 text-sm ${size === "glance" ? "grid-cols-2" : "grid-cols-2 sm:grid-cols-4"}`}>
        <Stat label="Nodes" value={s.nodes_ready === s.nodes ? `${s.nodes}` : `${s.nodes_ready} of ${s.nodes} ready`} warn={s.nodes_ready !== s.nodes} />
        <Stat label="Pods running" value={`${s.pods_running} of ${s.pods}`} />
        {size !== "glance" && <Stat label="Namespaces" value={`${s.namespaces}`} />}
        {size !== "glance" && <Stat label="Workloads" value={health.state === "ready" ? `${health.total}` : "-"} />}
        {size === "glance" && !metricsOff && s.cpu && <Stat label="CPU" value={`${Math.round(percent(s.cpu))}%`} />}
        {size === "glance" && !metricsOff && s.memory && <Stat label="Memory" value={`${Math.round(percent(s.memory))}%`} />}
      </dl>

      {size !== "glance" && !metricsOff && (
        <div className="flex flex-col gap-2.5">
          {s.cpu && <Meter label="CPU" gauge={s.cpu} t={thresholds.cpu} detail={detailed ? `${cores(s.cpu.used)} of ${cores(s.cpu.capacity)} cores` : null} />}
          {s.memory && <Meter label="Memory" gauge={s.memory} t={thresholds.memory} detail={detailed ? `${bytes(s.memory.used)} of ${bytes(s.memory.capacity)}` : null} />}
          {s.disk && <Meter label="Disk" gauge={s.disk} t={DEFAULT_THRESHOLDS} detail={detailed ? `${bytes(s.disk.used)} of ${bytes(s.disk.capacity)}` : null} />}
          {!s.metrics && <MetricsMissing summary={s} />}
        </div>
      )}
      {size === "glance" && !metricsOff && !s.metrics && <MetricsMissing summary={s} brief />}

      {detailed && !metricsOff && s.metrics && (
        <div className={`grid gap-4 ${large ? "" : "sm:grid-cols-2"}`}>
          <Trend label="CPU, 24 hours" field="cpu" points={usage.data ?? []} large={large} />
          <Trend label="Memory, 24 hours" field="memory" points={usage.data ?? []} large={large} />
        </div>
      )}

      {detailed && (
        <div className="flex flex-col gap-1.5">
          <p className="text-xs font-medium text-subtle">
            {attention.length ? `Needs attention (${attention.length})` : "Workloads"}
          </p>
          {health.state === "loading" ? (
            <SkeletonRows rows={2} />
          ) : health.state !== "ready" ? (
            <p className="text-sm text-muted">{health.error ?? "KubeiQ could not read the workloads"}</p>
          ) : attention.length === 0 ? (
            <p className="text-sm text-muted">{health.total === 0 ? "No workloads here yet" : `All ${health.total} workloads are healthy`}</p>
          ) : (
            <ul className="flex flex-col">
              {attention.slice(0, large ? 10 : 3).map((w) => {
                const broken = brokenObject(w);
                return (
                  <li key={`${w.ref}|${w.broken ?? ""}`} className="flex items-center gap-2 border-t border-border/70 py-2 text-sm first:border-t-0">
                    <Dot tone={w.status === "failing" ? "critical" : "warning"} label={w.status === "failing" ? "Failing" : "Degraded"} />
                    <ProductLink plain="min-w-0 flex-1 truncate" href={managerHref(cluster.id, broken)} className="min-w-0 flex-1 truncate hover:underline">
                      <span className="font-medium">{broken.name}</span>
                      <span className="ml-2 text-xs text-subtle">{w.problem || w.reason || `${broken.kind} in ${broken.namespace}`}</span>
                    </ProductLink>
                    {access.can("investigate", cluster.id, w.namespace) && (
                      <ProductLink href={investigateHref(cluster.id, w)} className="shrink-0 text-sm font-medium text-accent hover:underline">
                        Investigate
                      </ProductLink>
                    )}
                  </li>
                );
              })}
            </ul>
          )}
        </div>
      )}

      {size === "full" && manager && (
        <div className="flex flex-col gap-1.5">
          <p className="text-xs font-medium text-subtle">Latest warnings</p>
          {events.isPending && <SkeletonRows rows={2} />}
          {events.isError && <p className="text-sm text-muted">The latest warnings did not load</p>}
          {events.data?.length === 0 && <p className="text-sm text-muted">No warning events</p>}
          <ul className="flex flex-col">
            {events.data?.map((e, i) => (
              <li key={i} className="flex items-start gap-2 border-t border-border/70 py-2 text-sm first:border-t-0">
                <span className="mt-0.5 text-warning">
                  <KindIcon resource={(e.kind ?? "").toLowerCase() + "s"} width={14} height={14} />
                </span>
                <span className="flex min-w-0 flex-1 flex-col">
                  <span className="truncate">
                    <span className="font-medium">{e.reason}</span>
                    <span className="ml-2 font-mono text-xs text-subtle">
                      {e.kind}/{e.name}
                    </span>
                  </span>
                  <span className="line-clamp-2 text-xs text-muted">{e.message}</span>
                </span>
                <TimeAgo value={e.last_seen} className="shrink-0 text-xs text-subtle" />
              </li>
            ))}
          </ul>
        </div>
      )}
      {large && (
        <div className="flex flex-wrap gap-2">
          {access.somewhere("investigate", cluster.id) && (
            <ProductLink href={`/doctor?cluster=${encodeURIComponent(cluster.id)}`} className={secondaryButton}>
              Investigate
            </ProductLink>
          )}
          <ProductLink href={`/map?cluster=${encodeURIComponent(cluster.id)}`} className={secondaryButton}>
            Open Map
          </ProductLink>
          {cluster.labels?.map((l) => <LabelChip key={l.name} label={l} />)}
        </div>
      )}
    </div>
  );
}

function Stat({ label, value, warn = false }: { label: string; value: string; warn?: boolean }) {
  return (
    <div className="flex flex-col">
      <dt className="text-xs text-subtle">{label}</dt>
      <dd className={`tabular-nums ${warn ? "text-warning" : "text-fg"} font-medium`}>{value}</dd>
    </div>
  );
}

function Meter({ label, gauge, t, detail }: { label: string; gauge: Gauge; t: Thresholds; detail: string | null }) {
  const value = percent(gauge);
  return (
    <div className="grid grid-cols-[64px_minmax(0,1fr)_auto] items-center gap-3 text-sm" title={`${label}: ${Math.round(value)}%`}>
      <span className="text-muted">{label}</span>
      <span className="h-1.5 overflow-hidden rounded-full bg-surface-2">
        <span className={`block h-full rounded-full ${USAGE_BAR[usageTone(value, t)]}`} style={{ width: `${Math.min(100, value)}%` }} />
      </span>
      <span className="text-right tabular-nums text-muted">
        {Math.round(value)}%{detail && <span className="ml-2 text-xs text-subtle">{detail}</span>}
      </span>
    </div>
  );
}

const METRICS_SERVER = "kubectl apply -f https://github.com/kubernetes-sigs/metrics-server/releases/latest/download/components.yaml";

/** Why usage is missing and, when metrics-server is what is missing, the command that adds it. */
function MetricsMissing({ summary, brief = false }: { summary: ClusterSummary; brief?: boolean }) {
  const reason = summary.metrics_error ?? "Usage needs metrics-server";
  // The smallest card keeps the reason only; the command is one click away under Open.
  const installable = !brief && /metrics-server/i.test(reason);
  return (
    <div className="flex flex-col gap-2">
      <p className="text-xs text-subtle">
        {reason}
        {installable && ". Install it with"}
      </p>
      {installable && <Terminal commands={[METRICS_SERVER]} />}
    </div>
  );
}

function Trend({ label, field, points, large }: { label: string; field: "cpu" | "memory"; points: Parameters<typeof Sparkline>[0]["points"]; large: boolean }) {
  return (
    <div className="flex flex-col gap-1.5">
      <span className="text-xs text-subtle">{label}</span>
      <Sparkline points={points} field={field} label={label} height={large ? 96 : 36} />
    </div>
  );
}
