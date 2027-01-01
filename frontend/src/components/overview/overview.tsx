"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import Link from "next/link";
import { useRef, useState } from "react";

import { headline, tone } from "@/components/doctor/history-list";
import { CheckIcon, ChevronDownIcon, GripIcon, MapIcon, RefreshIcon, StethoscopeIcon } from "@/components/icons";
import { ARRANGE_FROM, CardGrid } from "@/components/overview/card-grid";
import { ClusterCards, SIZES, type CardSize, type CardSort, type ClusterLayout } from "@/components/overview/cluster-cards";
import { type ClusterHealth, useFleet } from "@/components/overview/use-fleet";
import { primaryButton, secondaryButton } from "@/components/settings/fields";
import { ProductLink } from "@/components/shared/product-link";
import { Ending, SeenBefore } from "@/components/shared/seen-before";
import { useMediaQuery } from "@/components/shared/use-media-query";
import { WhatChanged } from "@/components/shared/what-changed";
import { EmptyState, ErrorState, Skeleton } from "@/components/states";
import { useScopedClusters } from "@/components/shell/status-bar";
import { Command, CommandBar, Dot, Essentials, PageHeader, Status, TimeAgo } from "@/components/ui";
import { useAccess } from "@/hooks/use-access";
import { useClusterName } from "@/hooks/use-cluster-name";
import { useMe } from "@/hooks/use-me";
import { usePreference } from "@/hooks/use-preferences";
import { useProducts } from "@/hooks/use-products";
import { api, type Gauge, type IntakeAlert, type WatchIncident } from "@/lib/api";
import { brokenObject, investigateHref, managerHref, type Workload, type WorkloadStatus } from "@/lib/fleet";
import { GRID_COLUMNS, moveCard, placeCards, resizeCard, savedFrom, type CardSpec, type PlacedCard, type SavedCard } from "@/lib/overview-layout";
import { exactTime } from "@/lib/time";
import { bytes } from "@/lib/usage";

const STATUS: Record<WorkloadStatus, { label: string; bar: string; text: string }> = {
  healthy: { label: "Healthy", bar: "bg-healthy", text: "text-fg" },
  degraded: { label: "Degraded", bar: "bg-warning", text: "text-warning" },
  failing: { label: "Failing", bar: "bg-danger", text: "text-danger" },
};
const ORDER: WorkloadStatus[] = ["healthy", "degraded", "failing"];
const plural = (n: number, one: string, many = `${one}s`) => `${n} ${n === 1 ? one : many}`;
/** Where an admin connects a cluster. */
const CONNECT_HREF = "/settings#clusters";

/** What the Needs Attention list can honestly say. */
type Checked = "loading" | "error" | "none" | "unchecked" | "checked";

/**
 * The cards of the page in their usual order. A new card goes here: a layout someone saved earlier
 * shows it after the card above it.
 */
const CARDS: (CardSpec & { label: string })[] = [
  { id: "clusters", label: "Clusters", span: 12, min: 12 },
  { id: "attention", label: "Needs Attention", span: 12, min: 6 },
  { id: "resolved", label: "Resolved Recently", span: 6, min: 4 },
  { id: "recent", label: "Recent Investigations", span: 6, min: 4 },
];

/** The user's own arrangement of this page; empty means the usual one. */
type OverviewLayout = ClusterLayout & { cards?: SavedCard[] };
const NO_LAYOUT: OverviewLayout = {};

export function Overview() {
  const fleet = useFleet();
  const resolved = useResolved();
  const [layout, setLayout] = usePreference<OverviewLayout>("overview.layout", NO_LAYOUT);
  const [prefs, setPrefs] = useFleetPrefs();
  const [arranging, setArranging] = useState(false);
  const roomy = useMediaQuery(ARRANGE_FROM);
  const access = useAccess();
  const recent = useProducts().has("doctor") && access.somewhere("investigate");
  const editButton = useRef<HTMLButtonElement>(null);
  const ready = fleet.health.filter((h) => h.state === "ready");
  const problems = ready.flatMap((h) => h.workloads.map((w) => ({ cluster: h.cluster.id, w })));
  const failing = ready.reduce((sum, h) => sum + h.counts.failing, 0);
  const degraded = ready.reduce((sum, h) => sum + h.counts.degraded, 0);
  const total = ready.reduce((sum, h) => sum + h.total, 0);
  const worst = ready.find((h) => h.counts.failing + h.counts.degraded > 0);
  const { current } = useScopedClusters();
  const { to } = useProducts();
  const scoped = fleet.health.find((h) => h.cluster.id === current?.id);
  const scope = scoped?.state === "ready" ? `cluster=${encodeURIComponent(scoped.cluster.id)}` : null;
  const investigate = scope && access.somewhere("investigate", scoped?.cluster.id) ? to(`/doctor?${scope}`) : null;
  const map = scope && to(`/map?${scope}`);
  const updated = Math.max(0, ...fleet.health.map((h) => h.updatedAt));
  const count = fleet.clusters.data?.length ?? 0;
  // The clusters did not load at all: say so instead of pretending there are none.
  const failed = fleet.clusters.isError && !fleet.clusters.data;
  const checked: Checked = failed
    ? "error"
    : ready.length
      ? "checked"
      : fleet.loading
        ? "loading"
        : count === 0
          ? "none"
          : "unchecked";

  // Clusters KubeiQ tried and could not read; the ones still loading are not counted against it.
  const unchecked = count - ready.length - fleet.health.filter((h) => h.state === "loading").length;

  let finding = "Checking your clusters";
  if (checked === "error") finding = "Your clusters did not load";
  else if (checked === "none") finding = "No clusters connected yet";
  else if (checked === "unchecked")
    finding = count === 1 ? "KubeiQ could not check your cluster" : `KubeiQ could not check any of your ${count} clusters`;
  else if (checked === "checked") {
    if (failing + degraded === 0)
      finding = `All ${plural(total, "workload")} are healthy across ${plural(ready.length, "cluster")}`;
    else {
      const where = ready.filter((h) => h.counts.failing + h.counts.degraded > 0).length;
      const parts = [failing && `${failing} failing`, degraded && `${degraded} degraded`]
        .filter(Boolean)
        .join(" and ");
      finding = `${parts} of ${plural(total, "workload")} ${
        where === 1 ? `in ${worst?.cluster.name}` : `across ${where} clusters`
      }`;
    }
    if (unchecked > 0) finding += `. ${plural(unchecked, "cluster")} could not be checked`;
  }

  const done = () => {
    setArranging(false);
    requestAnimationFrame(() => editButton.current?.focus());
  };
  const editing = arranging && roomy && !failed;
  const customised = Object.keys(layout).length > 0 || prefs.sort === "custom";
  // Nothing resolved lately: the card would only add noise, so it shows just while arranging.
  const ended = editing || resolved.length > 0;
  // One cluster that answers is described by Essentials; the ledger is for comparing several.
  const ledger = count !== 1 || fleet.health[0]?.state !== "ready";
  const cards = placeCards(
    CARDS.filter((c) => (c.id === "recent" ? recent : c.id === "resolved" ? ended : c.id === "clusters" ? ledger : true))
      // Nothing beside it: it takes the row.
      .map((c) => ((c.id === "recent" && !ended) || (c.id === "resolved" && !recent) ? { ...c, span: GRID_COLUMNS } : c)),
    layout.cards,
  );
  const setCards = (next: PlacedCard[]) => setLayout({ ...layout, cards: savedFrom(next, layout.cards) });
  const nodes: Record<string, React.ReactNode> = {
    clusters: failed ? (
      <section className="rounded-lg border border-border">
        <ErrorState title="Your clusters did not load" error={fleet.clusters.error} onRetry={fleet.refetch} />
      </section>
    ) : (
      <Fleet
        health={fleet.health}
        loading={fleet.clusters.isPending}
        prefs={prefs}
        onPrefs={setPrefs}
        layout={layout}
        editing={editing}
        onLayout={(next) => {
          setLayout({ ...layout, ...next });
          if (next.clusters !== layout.clusters && prefs.sort !== "custom") setPrefs({ sort: "custom" });
        }}
      />
    ),
    attention: <NeedsAttention problems={problems} checked={checked} unchecked={unchecked} onRetry={fleet.refetch} />,
    resolved: <ResolvedRecently resolved={resolved} />,
    recent: <RecentInvestigations />,
  };

  return (
    <div className="flex flex-col gap-6 p-4 sm:p-6">
      <PageHeader title={count === 1 && scoped ? scoped.cluster.name : "Overview"} subline={count === 1 && scoped?.state === "ready" ? "Kubernetes cluster" : capitalise(finding)} />
      <CommandBar end={!editing && updated > 0 && <span className="hidden sm:inline">Updated {clock(updated)}</span>}>
        {editing ? (
          <>
            <Command icon={<CheckIcon />} autoFocus onClick={done}>
              Done
            </Command>
            <Command
              icon={<RefreshIcon />}
              disabled={!customised}
              onClick={() => {
                setLayout(NO_LAYOUT);
                if (prefs.sort === "custom") setPrefs({ sort: FLEET_DEFAULT.sort });
              }}
            >
              Reset Layout
            </Command>
          </>
        ) : (
          <>
            {investigate && (
              <Command icon={<StethoscopeIcon />} href={investigate}>
                Investigate
              </Command>
            )}
            {map && (
              <Command icon={<MapIcon />} href={map}>
                Open Map
              </Command>
            )}
            <Command icon={<RefreshIcon className={fleet.fetching ? "animate-spin [animation-duration:1.2s]" : ""} />} onClick={fleet.refetch}>
              Refresh
            </Command>
            {roomy && !failed && count > 0 && (
              <Command icon={<GripIcon />} ref={editButton} onClick={() => setArranging(true)}>
                Edit Layout
              </Command>
            )}
          </>
        )}
      </CommandBar>

      {editing && (
        <p className="rounded-lg bg-surface px-4 py-3 text-sm text-muted">
          Drag a card by its name to move it, or by its right edge to change its width. On the keyboard, the arrow keys do the
          same. Changes save as you go
        </p>
      )}
      <LicenseNotice />
      <AINotice />
      <OutsideProjectNotice />
      {scoped && !editing && <ClusterEssentials health={scoped} title={count === 1 ? "Essentials" : scoped.cluster.name} />}

      <CardGrid
        stacked
        className=""
        editing={editing}
        cards={cards.map((card) => ({
          ...card,
          label: CARDS.find((c) => c.id === card.id)!.label,
          node: nodes[card.id],
          live: card.id === "clusters",
        }))}
        onMove={(id, to) => setCards(moveCard(cards, id, to))}
        onResize={(id, w) => setCards(resizeCard(cards, id, w))}
      />
    </div>
  );
}

/** The cluster in scope at a glance: its state, version and nodes, and how full it is. */
function ClusterEssentials({ health, title }: { health: ClusterHealth; title: string }) {
  const { cluster, counts, total, state } = health;
  const summary = useQuery({
    queryKey: ["cluster-summary", cluster.id],
    queryFn: () => api.clusterSummary(cluster.id),
    refetchInterval: 30_000,
  });
  const admin = useMe().data?.role === "admin";
  const s = summary.data;
  const bad = counts.failing + counts.degraded;
  const notReady = s?.nodes != null && s.nodes_ready != null ? s.nodes - s.nodes_ready : 0;
  const usage = (gauge: Gauge | null | undefined, format: (n: number) => string, unit = "") =>
    gauge && gauge.capacity > 0 ? `${Math.round((100 * gauge.used) / gauge.capacity)}%, ${format(gauge.used)} of ${format(gauge.capacity)}${unit}` : null;

  return (
    <Essentials
      title={title}
      items={[
        [
          "Status",
          state === "loading" ? (
            <Skeleton className="h-4 w-40" />
          ) : state !== "ready" ? (
            <span className="flex flex-col gap-1">
              <Status tone="critical">{SUB[state]}</Status>
              {health.error && <span className="break-words text-muted">{health.error}</span>}
              {admin && state !== "error" && (
                <Link href={CONNECT_HREF} className="w-fit font-medium text-accent hover:underline">
                  Fix in Settings
                </Link>
              )}
            </span>
          ) : total === 0 ? (
            <Status tone="info">Nothing runs here yet</Status>
          ) : bad ? (
            <Status tone={counts.failing ? "critical" : "warning"}>
              {[counts.failing && `${counts.failing} failing`, counts.degraded && `${counts.degraded} degraded`].filter(Boolean).join(", ")} of {plural(total, "workload")}
            </Status>
          ) : (
            <Status tone="healthy">All {plural(total, "workload")} healthy</Status>
          ),
        ],
        ["Kubernetes version", s?.version ?? cluster.status?.version],
        [
          "Nodes",
          s?.nodes != null && (
            <Status tone={notReady ? "critical" : "healthy"}>{notReady ? `${notReady} of ${s.nodes} not ready` : `${s.nodes} ready`}</Status>
          ),
        ],
        ["Namespaces", s?.namespaces],
        ["Pods", s?.pods != null && (s.pods_running != null ? `${s.pods_running} running of ${s.pods}` : s.pods)],
        ["CPU", usage(s?.cpu, (n) => `${Number(n.toFixed(1))}`, " cores")],
        ["Memory", usage(s?.memory, bytes)],
      ]}
    />
  );
}

function capitalise(text: string) {
  return text.charAt(0).toUpperCase() + text.slice(1);
}

function clock(ms: number) {
  return new Date(ms).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
}

/**
 * Admins: connected clusters that no project holds are invisible everywhere (ADR 0012), so say
 * so and offer to add them (with one project, in one click).
 */
function OutsideProjectNotice() {
  const me = useMe();
  const admin = me.data?.role === "admin";
  const queryClient = useQueryClient();
  const connected = useQuery({ queryKey: ["clusters", "connected"], queryFn: api.connectedClusters, enabled: admin });
  const projects = useQuery({ queryKey: ["projects"], queryFn: api.projects, enabled: admin });
  const add = useMutation({
    mutationFn: (ids: string[]) => {
      const project = projects.data![0];
      return api.updateProject(project.id, {
        name: project.name,
        description: project.description,
        members: project.members,
        scopes: [...project.scopes, ...ids.map((id) => ({ cluster_id: id, namespaces: [] }))],
      });
    },
    onSuccess: () => {
      for (const key of [["projects"], ["plan"], ["clusters"]]) queryClient.invalidateQueries({ queryKey: key });
    },
  });
  if (!admin || !connected.data || !projects.data?.length) return null;
  const held = new Set(projects.data.flatMap((p) => p.scopes.map((s) => s.cluster_id)));
  // Contexts that log in through a CLI cannot be used anyway; Settings offers to fix them.
  const outside = connected.data.filter((c) => !c.hidden && !c.login && !held.has(c.id));
  if (!outside.length) return null;
  const names = outside.map((c) => c.name);
  const label = names.length === 1 ? names[0] : `${names.length} clusters (${names.slice(0, 3).join(", ")})`;
  return (
    <div className="flex flex-wrap items-center justify-between gap-x-6 gap-y-2 rounded-lg bg-surface px-4 py-3 text-sm">
      <p className="text-muted">
        <span className="font-medium text-fg">{label}</span> {names.length === 1 ? "is" : "are"} connected
        but not in a project, so KubeiQ does not show {names.length === 1 ? "it" : "them"}
      </p>
      {add.error && <span className="text-sm text-danger">{(add.error as Error).message}</span>}
      {projects.data.length === 1 ? (
        <button
          type="button"
          onClick={() => add.mutate(outside.map((c) => c.id))}
          disabled={add.isPending}
          className="font-medium text-accent hover:underline disabled:opacity-60"
        >
          {add.isPending ? "Adding" : `Add to ${projects.data[0].name}`}
        </button>
      ) : (
        <Link href="/settings#projects" className="font-medium text-accent hover:underline">
          Open Projects
        </Link>
      )}
    </div>
  );
}

/** Admins: a license that ended, or that cannot be used, before anyone runs into a limit. */
function LicenseNotice() {
  const admin = useMe().data?.role === "admin";
  const plan = useQuery({ queryKey: ["plan"], queryFn: api.plan, enabled: admin });
  if (!admin || !plan.data?.license?.notice) return null;
  return (
    <div className="flex flex-wrap items-center justify-between gap-x-6 gap-y-2 rounded-lg border border-warning/40 bg-warning-soft px-4 py-3 text-sm">
      <p className="max-w-[80ch]">{plan.data.license.notice}</p>
      <Link href="/settings#license" className="font-medium text-accent hover:underline">
        Open License
      </Link>
    </div>
  );
}

/** Shown until an AI model is configured, so users know what they are missing. */
function AINotice() {
  const admin = useMe().data?.role === "admin"; // only an admin may read these settings, or add a model
  const ai = useQuery({ queryKey: ["settings", "ai"], queryFn: api.aiSettings, retry: false, enabled: admin });
  const doctor = useProducts().has("doctor");
  if (!doctor || !ai.data || ai.data.active_model) return null;
  return (
    <div className="flex flex-wrap items-center justify-between gap-x-6 gap-y-2 rounded-lg bg-surface px-4 py-3 text-sm">
      <p className="text-muted">
        <span className="font-medium text-fg">AI investigations are off.</span> Known problems still
        get a root cause and a fix command; a model explains the rest
      </p>
      <Link href="/settings#ai" className="font-medium text-accent hover:underline">
        Add a Model
      </Link>
    </div>
  );
}

function Panel({
  title,
  meta,
  action,
  children,
  className = "",
}: {
  title: string;
  meta?: React.ReactNode;
  action?: React.ReactNode;
  children: React.ReactNode;
  className?: string;
}) {
  return (
    <section className={`flex flex-1 flex-col bg-bg ${className}`}>
      <div className="flex min-h-12 flex-wrap items-center justify-between gap-x-4 gap-y-1 py-2.5">
        <div className="flex items-baseline gap-2">
          <h2 className="text-base font-semibold">{title}</h2>
          {meta && <span className="text-sm text-subtle">{meta}</span>}
        </div>
        {action}
      </div>
      {children}
    </section>
  );
}

/* ---------- The fleet: cluster cards or the ledger, the user's choice ---------- */

type FleetPrefs = { view: "cards" | "ledger"; size: CardSize; sort: CardSort; labels: string[] };
const FLEET_DEFAULT: FleetPrefs = { view: "ledger", size: "standard", sort: "health", labels: [] };

function Segmented<T extends string>({ value, options, onChange, label }: { value: T; options: [T, string][]; onChange: (v: T) => void; label: string }) {
  return (
    <div role="radiogroup" aria-label={label} className="flex rounded-lg border border-control p-0.5">
      {options.map(([id, text]) => (
        <button
          key={id}
          type="button"
          role="radio"
          aria-checked={value === id}
          onClick={() => onChange(id)}
          className={`h-7 rounded-md px-2.5 text-sm transition-colors ${value === id ? "bg-surface-2 font-medium text-fg" : "text-muted hover:text-fg"}`}
        >
          {text}
        </button>
      ))}
    </div>
  );
}

function useFleetPrefs(): [FleetPrefs, (patch: Partial<FleetPrefs>) => void] {
  const [saved, save] = usePreference<Partial<FleetPrefs>>("overview", FLEET_DEFAULT);
  const prefs = { ...FLEET_DEFAULT, ...saved };
  return [prefs, (patch) => save({ ...prefs, ...patch })];
}

/** Cards or ledger (remembered per user), with sizes, sort and label filters for the cards. */
function Fleet({
  health,
  loading,
  prefs,
  onPrefs: set,
  layout,
  editing,
  onLayout,
}: {
  health: ClusterHealth[];
  loading: boolean;
  prefs: FleetPrefs;
  onPrefs: (patch: Partial<FleetPrefs>) => void;
  layout: ClusterLayout;
  editing: boolean;
  onLayout: (layout: ClusterLayout) => void;
}) {
  const allLabels = [...new Map(health.flatMap((h) => h.cluster.labels ?? []).map((l) => [l.name, l])).values()];
  const active = prefs.labels.filter((l) => allLabels.some((a) => a.name === l));

  return (
    <div className="flex flex-col gap-3">
      <div className="flex flex-wrap items-center gap-2">
        <Segmented
          label="View"
          value={prefs.view}
          options={[
            ["cards", "Cards"],
            ["ledger", "Ledger"],
          ]}
          onChange={(view) => set({ view })}
        />
        {prefs.view === "cards" && (
          <>
            <Segmented label="Card size" value={prefs.size} options={SIZES} onChange={(size) => set({ size })} />
            <select
              aria-label="Sort clusters"
              value={prefs.sort}
              onChange={(e) => set({ sort: e.target.value as CardSort })}
              className="h-8 rounded-lg border border-control bg-bg px-2 text-sm text-fg focus:border-accent"
            >
              <option value="health">Sort by health</option>
              <option value="name">Sort by name</option>
              <option value="cpu">Sort by CPU</option>
              <option value="memory">Sort by memory</option>
              {(layout.clusters || prefs.sort === "custom") && <option value="custom">My order</option>}
            </select>
            {allLabels.length > 0 && (
              <div className="flex flex-wrap items-center gap-1.5" aria-label="Filter by label">
                {allLabels.map((l) => {
                  const on = active.includes(l.name);
                  return (
                    <button
                      key={l.name}
                      type="button"
                      aria-pressed={on}
                      onClick={() => set({ labels: on ? active.filter((a) => a !== l.name) : [...active, l.name] })}
                      className={`h-7 rounded-full border px-2.5 text-xs transition-colors ${
                        on ? "border-accent font-medium text-fg" : "border-control text-muted hover:text-fg"
                      }`}
                    >
                      {l.name}
                    </button>
                  );
                })}
                {active.length > 0 && (
                  <button type="button" onClick={() => set({ labels: [] })} className="px-1 text-xs text-subtle hover:text-fg">
                    Clear
                  </button>
                )}
              </div>
            )}
          </>
        )}
      </div>
      {prefs.view === "cards" ? (
        loading ? (
          <LedgerSkeleton />
        ) : health.length === 0 ? (
          <Ledger health={health} loading={false} />
        ) : (
          <ClusterCards health={health} size={prefs.size} sort={prefs.sort} labels={active} layout={layout} editing={editing} onLayout={onLayout} />
        )
      ) : (
        <div inert={editing}>
          <Ledger health={health} loading={loading} />
        </div>
      )}
    </div>
  );
}

/* ---------- The cluster ledger: one row per cluster, its workloads as a 100% bar ---------- */

function Legend() {
  return (
    <ul className="flex items-center gap-4 text-xs text-muted">
      {ORDER.map((s) => (
        <li key={s} className="flex items-center gap-1.5">
          <span className={`h-2.5 w-2.5 rounded-[2px] ${STATUS[s].bar}`} />
          {STATUS[s].label}
        </li>
      ))}
    </ul>
  );
}

function Ledger({ health, loading }: { health: ClusterHealth[]; loading: boolean }) {
  const workloads = health.reduce((sum, h) => sum + h.total, 0);
  return (
    <Panel
      title="Cluster Ledger"
      meta={
        health.length
          ? `${plural(health.length, "cluster")} · ${plural(workloads, "workload")}`
          : undefined
      }
      action={<Legend />}
    >
      {loading ? (
        <LedgerSkeleton />
      ) : health.length === 0 ? (
        <NoClusters />
      ) : (
        <div
          role="table"
          aria-label="Workload health by cluster"
          className="flex flex-col border-t border-border"
        >
          <div
            role="row"
            className="hidden h-9 items-center gap-5 px-4 text-xs text-subtle lg:grid lg:grid-cols-[minmax(160px,220px)_minmax(0,1fr)_repeat(3,64px)_80px]"
          >
            <span role="columnheader">Cluster and namespaces</span>
            <span role="columnheader">Workload health</span>
            {ORDER.map((s) => (
              <span key={s} role="columnheader" className="text-right">
                {STATUS[s].label}
              </span>
            ))}
            <span role="columnheader" className="sr-only">
              Actions
            </span>
          </div>
          {health.map((h) => (
            <ClusterRows key={h.cluster.id} health={h} />
          ))}
        </div>
      )}
    </Panel>
  );
}

/** Nothing is connected: admins get the way in, everyone else is told who to ask. */
function NoClusters() {
  const me = useMe();
  const admin = me.data?.role === "admin";
  return (
    <EmptyState
      className="border-t border-border"
      title="Connect a Cluster"
      text={
        admin
          ? "KubeiQ shows the health of your workloads as soon as a cluster is connected. It takes one command"
          : "No cluster is shared with you yet. Ask an admin to connect one and add it to your project"
      }
      action={
        admin ? (
          <Link href={CONNECT_HREF} className={primaryButton}>
            Connect a Cluster
          </Link>
        ) : undefined
      }
    />
  );
}

const NAMESPACE_ROWS = 5;
const SUB: Record<Exclude<ClusterHealth["state"], "ready">, string> = {
  offline: "Unreachable",
  "no-access": "No access",
  error: "Could not read workloads",
  loading: "Reading workloads",
};

function ClusterRows({ health }: { health: ClusterHealth }) {
  const [all, setAll] = useState(false);
  const { cluster, namespaces, counts, state } = health;
  const shown = all ? namespaces : namespaces.slice(0, NAMESPACE_ROWS);
  const hidden = namespaces.length - shown.length;
  const mapHref = useProducts().to(`/map?cluster=${encodeURIComponent(cluster.id)}`);
  const admin = useMe().data?.role === "admin";

  return (
    <div role="rowgroup" className="border-t border-border first:border-t-0 lg:first:border-t">
      <LedgerRow
        strong
        name={cluster.name}
        sub={state === "ready" ? `Kubernetes ${cluster.status?.version ?? ""} · ${plural(health.total, "workload")}` : SUB[state]}
        counts={state === "ready" ? counts : null}
        state={state}
        error={health.error}
        action={
          state === "offline" || state === "no-access" ? (
            admin && (
              <Link href={CONNECT_HREF} className="text-sm font-medium text-accent hover:underline">
                Fix in Settings
              </Link>
            )
          ) : (
            mapHref && (
              <Link href={mapHref} className="text-sm font-medium text-muted transition-colors hover:text-fg">
                Open Map
              </Link>
            )
          )
        }
      />
      {state === "ready" &&
        shown.map((ns) => (
          <LedgerRow
            key={ns.namespace}
            name={ns.namespace}
            sub={ns.workloads.length === 1 ? "1 workload needs attention" : `${ns.workloads.length} workloads need attention`}
            counts={{ healthy: null, degraded: ns.degraded, failing: ns.failing }}
            names={ns.workloads.map((w) => w.name)}
            state="ready"
            action={
              mapHref && (
                <Link
                  href={`${mapHref}&namespace=${encodeURIComponent(ns.namespace)}`}
                  className="text-sm text-subtle transition-colors hover:text-fg"
                >
                  Map
                </Link>
              )
            }
          />
        ))}
      {state === "ready" && (hidden > 0 || all) && namespaces.length > NAMESPACE_ROWS && (
        <button
          type="button"
          onClick={() => setAll((v) => !v)}
          className="w-full px-4 py-2.5 text-left text-sm text-muted transition-colors hover:bg-surface hover:text-fg lg:pl-9"
        >
          {all ? "Show fewer namespaces" : `Show ${plural(hidden, "more namespace")}`}
        </button>
      )}
    </div>
  );
}

/** A namespace row knows its problems but not how many healthy workloads sit beside them. */
type RowCounts = { healthy: number | null; degraded: number; failing: number };

function LedgerRow({
  name,
  sub,
  counts,
  names,
  state,
  error,
  action,
  strong = false,
}: {
  name: string;
  sub: string;
  counts: RowCounts | null;
  /** Namespace rows: the workloads that need attention, in place of the bar. */
  names?: string[];
  state: ClusterHealth["state"];
  error?: string | null;
  action: React.ReactNode;
  strong?: boolean;
}) {
  const total = counts ? (counts.healthy ?? 0) + counts.degraded + counts.failing : 0;
  return (
    <div
      role="row"
      className={`grid grid-cols-[minmax(0,1fr)_auto] items-center gap-x-5 gap-y-2 px-4 lg:grid-cols-[minmax(160px,220px)_minmax(0,1fr)_repeat(3,64px)_80px] ${
        strong ? "py-4" : "border-t border-border/70 py-2.5"
      }`}
    >
      <div role="cell" className={`flex min-w-0 flex-col ${strong ? "" : "lg:pl-5"}`}>
        <span
          className={`truncate text-sm ${strong ? "font-semibold text-fg" : "text-muted"}`}
        >
          {name}
        </span>
        <span className="truncate text-xs text-subtle">{sub}</span>
      </div>

      <div role="cell" className="order-last col-span-2 min-w-0 lg:order-none lg:col-span-1">
        {names ? (
          <span className="block truncate font-mono text-xs text-muted" title={names.join(", ")}>
            {names.join(", ")}
          </span>
        ) : counts && counts.healthy !== null && total > 0 ? (
          <HealthBar counts={{ healthy: counts.healthy, degraded: counts.degraded, failing: counts.failing }} thick={strong} />
        ) : state === "loading" ? (
          <Skeleton className={`w-full rounded-[3px] ${strong ? "h-3" : "h-1.5"}`} />
        ) : state === "ready" ? (
          <span className="text-sm text-subtle">No workloads</span>
        ) : (
          <span className={`block truncate text-sm ${state === "no-access" ? "text-warning" : "text-danger"}`} title={error ?? undefined}>
            {error}
          </span>
        )}
      </div>

      {ORDER.map((s) => {
        const n = counts ? counts[s] : null;
        return (
          <span
            key={s}
            role="cell"
            className={`hidden text-right tabular-nums lg:block ${strong ? "text-[15px] font-medium" : "text-sm"} ${
              !n ? "text-subtle" : STATUS[s].text
            }`}
          >
            {n ?? "-"}
          </span>
        );
      })}

      {/* The action stays on screen at every width; the counts fold into words below lg. */}
      <div role="cell" className="flex items-center justify-end gap-3">
        {counts && (
          <span className="text-xs tabular-nums text-muted lg:hidden">
            {[
              counts.failing > 0 && (
                <span key="failing" className="text-danger">
                  {counts.failing} failing
                </span>
              ),
              counts.degraded > 0 && (
                <span key="degraded" className="text-warning">
                  {counts.degraded} degraded
                </span>
              ),
              counts.healthy !== null && <span key="healthy">{counts.healthy} healthy</span>,
            ]
              .filter(Boolean)
              .flatMap((part, i) => (i ? [" · ", part] : [part]))}
          </span>
        )}
        {action && <span className="shrink-0">{action}</span>}
      </div>
    </div>
  );
}

/** A 100% stacked bar: healthy, degraded, failing, split by 2px seams. */
function HealthBar({ counts, thick }: { counts: Record<WorkloadStatus, number>; thick: boolean }) {
  const label = ORDER.map((s) => `${counts[s]} ${STATUS[s].label.toLowerCase()}`).join(", ");
  return (
    <div
      role="img"
      aria-label={label}
      title={label}
      className={`flex w-full gap-[2px] overflow-hidden rounded-[3px] ${thick ? "h-3" : "h-1.5"}`}
    >
      {ORDER.filter((s) => counts[s] > 0).map((s) => (
        <span
          key={s}
          className={`${STATUS[s].bar} h-full origin-left transition-[flex-grow] duration-500`}
          style={{ flexGrow: counts[s], flexBasis: 0 }}
        />
      ))}
    </div>
  );
}

function LedgerSkeleton() {
  return (
    <div role="status" aria-label="Loading clusters" className="flex flex-col gap-3 border-t border-border px-4 py-4">
      <Skeleton className="h-4 w-40" />
      <Skeleton className="h-3 w-full rounded-[3px]" />
    </div>
  );
}

/* ---------- What to do: every workload that needs attention, each with Investigate ---------- */

const ATTENTION_ROWS = 20;
const PROBLEM_ROW = "md:grid-cols-[minmax(150px,1fr)_170px_minmax(0,2.2fr)_170px] gap-x-4";

function NeedsAttention({
  problems,
  checked,
  unchecked,
  onRetry,
}: {
  problems: { cluster: string; w: Workload }[];
  checked: Checked;
  /** Clusters whose workloads could not be read, so "nothing" is not claimed for them. */
  unchecked: number;
  onRetry: () => void;
}) {
  const [all, setAll] = useState(false);
  const { can } = useAccess();
  const nameOf = useClusterName();
  // What Watch knows about each problem: since when, and whether it keeps coming back.
  const incidents = useIncidents();
  const history = new Map(
    (incidents.data ?? []).filter((i) => i.status === "open").map((i) => [`${i.cluster_id}|${i.workload}`, i]),
  );
  // Alerts other tools sent about the same workloads, with the diagnosis they got.
  const alerts = useQuery({ queryKey: ["alerts"], queryFn: () => api.alerts(), refetchInterval: 60_000 });
  const alerted = new Map(
    (alerts.data ?? [])
      .filter((a) => a.status === "firing" && a.investigation_id && a.workload)
      .map((a) => [`${a.cluster_id}|${a.workload}`, a]),
  );
  const several = new Set(problems.map((p) => p.cluster)).size > 1;
  const shown = all ? problems : problems.slice(0, ATTENTION_ROWS);
  const groups = [
    ...shown
      .reduce((map, p) => {
        const key = `${p.cluster}|${p.w.namespace}`;
        return map.set(key, [...(map.get(key) ?? []), p]);
      }, new Map<string, typeof shown>())
      .entries(),
  ];
  const [closed, setClosed] = useState<Set<string>>(new Set());
  const toggle = (key: string) =>
    setClosed((was) => {
      const next = new Set(was);
      if (!next.delete(key)) next.add(key);
      return next;
    });
  return (
    <Panel
      title="Needs Attention"
      meta={problems.length ? problems.length : undefined}
      action={
        problems.length > ATTENTION_ROWS ? (
          <button
            type="button"
            onClick={() => setAll((v) => !v)}
            className="text-sm font-medium text-muted transition-colors hover:text-fg"
          >
            {all ? "Show Fewer" : `View All ${problems.length}`}
          </button>
        ) : undefined
      }
    >
      <ul className="flex flex-col border-t border-border">
        {checked === "loading" && (
          <li role="status" aria-label="Loading">
            {[0, 1, 2].map((i) => (
              <div key={i} className="flex h-[68px] flex-col justify-center gap-2 px-4">
                <Skeleton className="h-3.5 w-48" />
                <Skeleton className="h-3 w-72 max-w-full" />
              </div>
            ))}
          </li>
        )}
        {checked === "error" && (
          <li>
            <ErrorState title="Workload health did not load" onRetry={onRetry} className="!py-8" />
          </li>
        )}
        {checked === "none" && (
          <li className="px-4 py-6 text-sm text-muted">Workloads that fail or degrade show up here once a cluster is connected</li>
        )}
        {checked === "unchecked" && (
          <li className="flex flex-wrap items-center gap-x-3 gap-y-2 px-4 py-6 text-sm text-muted">
            No cluster could be checked, so KubeiQ cannot say what needs attention
            <button type="button" onClick={onRetry} className="font-medium text-accent hover:underline">
              Try Again
            </button>
          </li>
        )}
        {checked === "checked" && problems.length === 0 && (
          <li className="px-4 py-6 text-sm text-muted">
            Nothing is failing. Every workload KubeiQ checked is running as expected
            {unchecked > 0 && `. ${plural(unchecked, "cluster")} could not be checked`}
          </li>
        )}
        {shown.length > 0 && (
          <li aria-hidden="true" className={`${PROBLEM_ROW} hidden h-9 items-center px-4 text-xs font-medium text-muted md:grid`}>
            <span>Name</span>
            <span>Type</span>
            <span>Problem</span>
            <span>Since</span>
          </li>
        )}
        {groups.map(([key, group]) => (
          <li key={key}>
            <button
              type="button"
              aria-expanded={!closed.has(key)}
              onClick={() => toggle(key)}
              className="flex h-9 w-full items-center gap-2 border-t border-border bg-surface-2 px-4 text-left text-sm font-semibold"
            >
              <ChevronDownIcon width={14} height={14} className={`shrink-0 transition-transform ${closed.has(key) ? "-rotate-90" : ""}`} />
              <span className="truncate">
                {group[0].w.namespace} ({group.length})
              </span>
              {several && <span className="truncate font-normal text-muted">{nameOf(group[0].cluster)}</span>}
            </button>
            {!closed.has(key) && (
              <ul className="flex flex-col">
                {group.map(({ cluster, w }) => (
                  <ProblemRow
                    key={`${w.ref}|${w.broken ?? ""}`}
                    cluster={cluster}
                    w={w}
                    incident={history.get(`${cluster}|${w.ref}`)}
                    alert={alerted.get(`${cluster}|${w.ref}`)}
                    investigate={can("investigate", cluster, w.namespace)}
                  />
                ))}
              </ul>
            )}
          </li>
        ))}
      </ul>
    </Panel>
  );
}

/** One broken object: its name, what it is, why it fails and since when. */
function ProblemRow({
  cluster,
  w,
  incident,
  alert,
  investigate,
}: {
  cluster: string;
  w: Workload;
  incident?: WatchIncident;
  alert?: IntakeAlert;
  investigate: boolean;
}) {
  const broken = brokenObject(w);
  // The workload runs; something it depends on is what is broken.
  const indirect = Boolean(w.broken) && (broken.kind !== w.kind || broken.name !== w.name);
  const more = [
    indirect && `Affects ${w.kind} ${w.name}`,
    incident && incident.recurrence > 1 && timesText(incident.recurrence),
    incident?.changes[0]?.headline,
  ].filter(Boolean);
  return (
    <li className={`${PROBLEM_ROW} grid items-start gap-y-0.5 border-t border-border px-4 py-2.5 text-sm transition-colors hover:bg-surface`}>
      <span className="flex min-w-0 items-center gap-2.5 md:pl-[22px]">
        <Dot tone={w.status === "failing" ? "critical" : "warning"} label={w.status === "failing" ? "Failing" : "Degraded"} />
        <ProductLink
          href={managerHref(cluster, broken)}
          plain="min-w-0 truncate font-medium"
          className="min-w-0 truncate font-medium text-accent hover:underline"
          title={broken.name}
        >
          {broken.name}
        </ProductLink>
      </span>
      <span className="truncate text-muted">{broken.kind}</span>
      <div className="flex min-w-0 flex-col gap-0.5">
        {/* Why it is failing (the root cause when rules know it), not just the symptom. */}
        <span className="line-clamp-2" title={w.reason || undefined}>
          {w.reason || w.problem || "Not ready"}
        </span>
        {more.length > 0 && <span className="text-[13px] text-muted">{more.join(" · ")}</span>}
        {alert && (
          <span className="flex min-w-0 flex-wrap gap-x-2 text-[13px] text-muted">
            <span className="min-w-0 truncate" title={alert.title}>
              Alert from {alert.source}: {alert.title}
            </span>
            <ProductLink href={`/doctor?id=${alert.investigation_id}&focus=${encodeURIComponent(alert.workload ?? "")}`} className="shrink-0 text-accent hover:underline">
              Open Diagnosis
            </ProductLink>
          </span>
        )}
        {incident && <SeenBefore memory={incident.memory} className="mt-2" />}
      </div>
      <span className="flex items-baseline justify-between gap-3 text-muted">
        {incident ? (
          <time dateTime={incident.first_seen} title={exactTime(incident.first_seen)} className="tabular-nums">
            {sinceText(incident.first_seen)}
          </time>
        ) : (
          <span />
        )}
        {investigate && (
          <ProductLink href={investigateHref(cluster, w)} className="shrink-0 font-medium text-accent hover:underline">
            Investigate
          </ProductLink>
        )}
      </span>
    </li>
  );
}

/** Open incidents and those resolved in the last day; shared by the panels on this page. */
function useIncidents() {
  return useQuery({ queryKey: ["incidents", 24], queryFn: () => api.incidents(24), refetchInterval: 60_000 });
}

/** "09:14" today, "19 Dec 09:14" before that. */
function sinceText(value: string) {
  const at = new Date(value);
  const time = at.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
  if (at.toDateString() === new Date().toDateString()) return time;
  return `${at.toLocaleDateString([], { day: "numeric", month: "short" })} ${time}`;
}

function timesText(count: number) {
  const word = ["", "", "second", "third", "fourth", "fifth"][count] ?? `${count}th`;
  return `${word} time in 7 days`;
}

function lasted(from: string, to: string) {
  const minutes = Math.max(1, Math.round((new Date(to).getTime() - new Date(from).getTime()) / 60_000));
  if (minutes < 60) return `${minutes} min`;
  const hours = Math.floor(minutes / 60);
  return hours < 48 ? `${hours} h ${minutes % 60} min` : `${Math.floor(hours / 24)} days`;
}

function useResolved() {
  return (useIncidents().data ?? [])
    .filter((i) => i.status === "resolved" && i.resolved_at)
    .sort((a, b) => (b.resolved_at ?? "").localeCompare(a.resolved_at ?? ""))
    .slice(0, 5);
}

/** What Watch saw end in the last day: the proof that a fix worked, and what to keep an eye on. */
function ResolvedRecently({ resolved }: { resolved: WatchIncident[] }) {
  const nameOf = useClusterName();
  return (
    <Panel title="Resolved Recently" meta="last 24 hours">
      <ul className="flex flex-col border-t border-border">
        {resolved.length === 0 && (
          <li className="px-4 py-6 text-sm text-muted">Problems that end show up here for a day. Without any, this card is hidden</li>
        )}
        {resolved.map((i) => {
          const [kind, , name] = i.workload.split("/");
          return (
            <li key={i.id} className="flex min-h-[60px] items-start gap-3 border-t border-border/70 px-4 py-2.5 first:border-t-0">
              <span className="pt-1 text-accent">
                <CheckIcon width={14} height={14} aria-label="Resolved" />
              </span>
              <div className="flex min-w-0 flex-1 flex-col gap-0.5">
                <span className="flex min-w-0 flex-wrap items-baseline gap-x-2">
                  <span className="truncate font-medium">{name ?? i.workload}</span>
                  <span className="truncate font-mono text-xs text-subtle">
                    {kind}
                    {i.namespace ? `/${i.namespace}` : ""}
                  </span>
                </span>
                <span className="line-clamp-2 text-sm text-muted" title={i.root_cause}>
                  {i.root_cause}
                </span>
                <span className="text-[13px] text-subtle">
                  {nameOf(i.cluster_id)} · lasted {lasted(i.first_seen, i.resolved_at ?? i.last_seen)} · resolved{" "}
                  <TimeAgo value={i.resolved_at} />
                </span>
                <WhatChanged changes={i.changes} clusterId={i.cluster_id} resolved className="mt-1.5" />
                {i.resolution && (
                  <details className="group mt-1.5 rounded-lg border border-border bg-bg">
                    <summary className="flex cursor-pointer select-none items-baseline gap-2 rounded-lg px-4 py-2.5 text-sm text-fg">
                      <span aria-hidden="true" className="text-subtle transition-transform group-open:rotate-90">
                        ›
                      </span>
                      <span className="min-w-0 break-words">{i.resolution.summary}</span>
                    </summary>
                    <div className="border-t border-border px-4 py-4">
                      <Ending episode={i.resolution} showSummary={false} />
                    </div>
                  </details>
                )}
              </div>
            </li>
          );
        })}
      </ul>
    </Panel>
  );
}

function RecentInvestigations() {
  const recent = useQuery({ queryKey: ["investigations", 6], queryFn: () => api.investigations(6) });
  const nameOf = useClusterName();
  return (
    <Panel
      title="Recent Investigations"
      action={
        <Link href="/doctor" className="text-sm font-medium text-muted transition-colors hover:text-fg">
          View All
        </Link>
      }
    >
      <ul className="flex flex-col border-t border-border">
        {recent.isPending && (
          <li role="status" aria-label="Loading">
            {[0, 1, 2].map((i) => (
              <div key={i} className="flex h-[60px] flex-col justify-center gap-2 px-4">
                <Skeleton className="h-3.5 w-32" />
                <Skeleton className="h-3 w-44" />
              </div>
            ))}
          </li>
        )}
        {recent.isError && (
          <li>
            <ErrorState title="Investigations did not load" error={recent.error} onRetry={() => recent.refetch()} className="!py-8" />
          </li>
        )}
        {recent.data?.length === 0 && (
          <li>
            <EmptyState
              className="!py-8"
              title="No Investigations Yet"
              text="Investigate a workload to see its root cause here"
              action={
                <Link href="/doctor" className={secondaryButton}>
                  Open Cluster Doctor
                </Link>
              }
            />
          </li>
        )}
        {recent.data?.map((item) => (
          <li key={item.id} className="border-t border-border/70 first:border-t-0">
            <Link
              href={`/doctor?id=${item.id}`}
              className="flex min-h-[70px] items-center gap-3 px-4 py-2.5 transition-colors hover:bg-surface"
            >
              <Dot tone={tone(item)} />
              <span className="flex min-w-0 flex-1 flex-col gap-0.5">
                <span className="truncate text-sm font-medium">{headline(item)}</span>
                <span className="truncate font-mono text-xs text-subtle">
                  {nameOf(item.cluster_id)}
                  {item.namespace ? `/${item.namespace}` : ""}
                </span>
              </span>
              <TimeAgo value={item.created_at} className="shrink-0 text-xs tabular-nums text-subtle" />
            </Link>
          </li>
        ))}
      </ul>
    </Panel>
  );
}
