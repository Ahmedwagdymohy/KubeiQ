"use client";

import { keepPreviousData, useQuery } from "@tanstack/react-query";
import Link from "next/link";
import { useEffect, useMemo, useRef, useState } from "react";

import { ChevronDownIcon } from "@/components/icons";
import { cellWidth, ColumnResizer, widthVariables } from "@/components/manager/column-resizer";
import { buildColumns, failing, type Column } from "@/components/manager/columns";
import { INVESTIGABLE } from "@/components/manager/kinds";
import { control } from "@/components/settings/fields";
import { EmptyState, ErrorState, SkeletonRows } from "@/components/states";
import { Spinner, Terminal } from "@/components/ui";
import { useAccess } from "@/hooks/use-access";
import { useLiveList } from "@/hooks/use-live-list";
import { useAllNamespaces } from "@/hooks/use-me";
import { usePreference } from "@/hooks/use-preferences";
import { useProducts } from "@/hooks/use-products";
import { useWorkspace } from "@/hooks/use-workspace";
import { api, watchUrl, type KindInfo, type ResourceRow } from "@/lib/api";
import { savedWidths, withChoices, type ColumnPrefs } from "@/lib/columns";

const smallButton = "h-9 rounded-lg border border-control px-3.5 text-sm font-medium transition-colors hover:bg-surface";

const POLL_MS = 15_000;
const VIRTUAL_FROM = 150;
const OVERSCAN = 12;

/** Columns that need metrics-server. */
const USAGE = new Set(["CPU", "Memory"]);
const METRICS_SERVER = "kubectl apply -f https://github.com/kubernetes-sigs/metrics-server/releases/latest/download/components.yaml";

type Sort = { id: string; desc: boolean } | null;

export function ResourceTable({
  cluster,
  kind,
  namespace,
  selected,
  onSelect,
  onNamespace,
}: {
  cluster: string;
  kind: KindInfo;
  namespace: string | null;
  selected: { namespace: string | null; name: string } | null;
  onSelect: (sel: { namespace: string | null; name: string }) => void;
  onNamespace?: (ns: string) => void;
}) {
  const [filter, setFilter] = useState("");
  const [sort, setSort] = useState<Sort>(null);
  const workspace = useWorkspace();
  const allNamespaces = useAllNamespaces(cluster);
  const [compactPref, setCompact] = usePreference<boolean | null>("table.compact", null);
  const compact = compactPref ?? workspace.compact_rows;
  const [prefs, setPrefs] = usePreference<ColumnPrefs>("columns", {});
  const kindId = `${kind.group || "core"}/${kind.resource}`;
  const queryKey = ["manager", "list", cluster, kind.group, kind.resource, namespace];
  const live = useLiveList(watchUrl(cluster, kind, namespace), queryKey);
  const { can } = useAccess();
  const list = useQuery({
    queryKey,
    queryFn: () => api.resources(cluster, kind, namespace),
    refetchInterval: live ? false : POLL_MS,
    placeholderData: keepPreviousData,
  });
  const clusters = useQuery({ queryKey: ["clusters"], queryFn: api.clusters });
  const settings = clusters.data?.find((c) => c.id === cluster)?.settings;
  const showNamespace = kind.namespaced && !namespace;
  // Usage needs metrics-server. Without it the CPU and Memory columns would be a column of
  // dashes: they are left out and the reason is said once, above the table.
  const summary = useQuery({ queryKey: ["cluster-summary", cluster], queryFn: () => api.clusterSummary(cluster), staleTime: 60_000 });
  const usageOff = settings?.metrics === false;
  const noMetrics = !usageOff && summary.data?.metrics === false;
  const hideUsage = usageOff || noMetrics;

  const all = useMemo(() => {
    if (!list.data) return [];
    const columns = buildColumns(kind, list.data, showNamespace, (ns) => onNamespace?.(ns), settings ? { cpu: settings.cpu, memory: settings.memory } : undefined);
    return hideUsage ? columns.filter((c) => !USAGE.has(c.id)) : columns;
  }, [list.data, kind, showNamespace, onNamespace, settings, hideUsage]);
  const hasUsage = kind.group === "" && (kind.resource === "pods" || kind.resource === "nodes");
  const saved = prefs[kindId];
  const ordered = useMemo(() => {
    const order = saved?.order ?? [];
    return [...all].sort((a, b) => {
      const ia = order.indexOf(a.id);
      const ib = order.indexOf(b.id);
      return (ia < 0 ? 999 : ia) - (ib < 0 ? 999 : ib);
    });
  }, [all, saved]);
  // Without saved choices: the column's own default and the workspace settings (General).
  const offByDefault = (c: Column) =>
    c.hidden || (!workspace.show_usage && USAGE.has(c.id)) || (!workspace.namespace_badges && c.id === "Namespace");
  const visibleColumns = ordered.filter((c) => (saved?.hidden ? !saved.hidden.includes(c.id) : !offByDefault(c)));

  // Name is always first and always shown.
  const columnIds = ["Name", ...visibleColumns.map((c) => c.id)];
  const widths = savedWidths(saved);

  const q = filter.trim().toLowerCase();
  const total = list.data?.rows.length ?? 0;
  const rows = useMemo(() => {
    const found = (list.data?.rows ?? []).filter(
      (r) => !q || r.name.toLowerCase().includes(q) || (r.namespace ?? "").includes(q),
    );
    if (!sort) return found;
    const col = all.find((c) => c.id === sort.id);
    const value = (r: ResourceRow) => (sort.id === "Name" ? r.name : (col?.sort(r) ?? ""));
    return [...found].sort((a, b) => {
      const x = value(a);
      const y = value(b);
      const order = typeof x === "number" && typeof y === "number" ? x - y : String(x).localeCompare(String(y), undefined, { numeric: true });
      return sort.desc ? -order : order;
    });
  }, [list.data, q, sort, all]);

  // Virtual rows: only what is on screen (plus a margin) is rendered on big lists.
  const scroller = useRef<HTMLDivElement>(null);
  const [view, setView] = useState({ top: 0, height: 800 });
  useEffect(() => {
    const el = scroller.current;
    if (!el) return;
    const resize = new ResizeObserver(() => setView((v) => ({ ...v, height: el.clientHeight })));
    resize.observe(el);
    return () => resize.disconnect();
  }, []);
  const rowHeight = compact ? 33 : 41;
  const virtual = rows.length > VIRTUAL_FROM;
  const first = virtual ? Math.max(0, Math.floor(view.top / rowHeight) - OVERSCAN) : 0;
  const last = virtual ? Math.min(rows.length, Math.ceil((view.top + view.height) / rowHeight) + OVERSCAN) : rows.length;
  const doctor = useProducts().has("doctor");
  const investigable = doctor && INVESTIGABLE.has(kind.kind) && kind.namespaced;

  // One row is in the tab order (the one last focused, else the open one, else the first);
  // the arrow keys move between rows.
  const rowKey = (r: ResourceRow) => `${r.namespace}/${r.name}`;
  const [cursor, setCursor] = useState<string | null>(null);
  const drawn = rows.slice(first, last);
  const openKey = selected ? `${selected.namespace}/${selected.name}` : null;
  const tabStop =
    (cursor !== null && drawn.some((r) => rowKey(r) === cursor) ? cursor : null) ??
    (openKey !== null && drawn.some((r) => rowKey(r) === openKey) ? openKey : null) ??
    (drawn[0] ? rowKey(drawn[0]) : null);
  const moveTo = (index: number) => {
    const el = scroller.current;
    if (!el || rows.length === 0) return;
    const to = Math.min(rows.length - 1, Math.max(0, index));
    setCursor(rowKey(rows[to]));
    const focusRow = () => el.querySelector<HTMLElement>(`tr[data-row="${to}"]`)?.focus();
    if (virtual && (to < first || to >= last)) {
      // The row is not drawn yet: scroll to it, then focus it once it is.
      el.scrollTop = to * rowHeight;
      requestAnimationFrame(() => requestAnimationFrame(focusRow));
    } else focusRow();
  };
  const page = Math.max(1, Math.floor(view.height / rowHeight) - 1);

  const header = (id: string, label: string, title?: string, numeric?: boolean) => {
    const index = columnIds.indexOf(id);
    const active = sort?.id === id;
    return (
      <th
        key={id}
        aria-sort={active ? (sort.desc ? "descending" : "ascending") : "none"}
        className={`relative overflow-hidden whitespace-nowrap px-4 py-2 font-medium ${index === 0 ? "sm:px-5" : ""} ${numeric ? "text-right" : ""}`}
        style={cellWidth(index)}
        title={title}
      >
        <button
          type="button"
          onClick={() => setSort(active ? (sort.desc ? null : { id, desc: true }) : { id, desc: false })}
          className={`inline-flex max-w-full items-center gap-1 hover:text-fg ${active ? "text-fg" : ""}`}
        >
          <span className="truncate">{label}</span>
          {active && <ChevronDownIcon width={12} height={12} className={`shrink-0 ${sort.desc ? "" : "rotate-180"}`} />}
        </button>
        <ColumnResizer
          index={index}
          ids={columnIds}
          label={label}
          widths={widths}
          onChange={(next) => setPrefs(withChoices(prefs, kindId, { widths: next }))}
        />
      </th>
    );
  };

  return (
    <div className="flex h-full flex-col">
      <div className="flex flex-wrap items-center gap-3 border-b border-border px-4 py-2.5 sm:px-5">
        <h2 className="font-semibold">{kind.label}</h2>
        {list.data && (
          <span className="text-sm tabular-nums text-subtle">{q ? `${rows.length} of ${total}` : total}</span>
        )}
        {live ? (
          <span className="flex items-center gap-1.5 text-xs text-muted" title="Updates as the cluster changes">
            <span className="h-1.5 w-1.5 rounded-full bg-healthy" />
            Live
          </span>
        ) : (
          list.isFetching && <Spinner />
        )}
        <div className="ml-auto flex min-w-0 max-w-full items-center gap-2">
          <ColumnMenu
            columns={ordered}
            visible={visibleColumns.map((c) => c.id)}
            compact={compact}
            onCompact={setCompact}
            onChange={(hidden, order) => setPrefs(withChoices(prefs, kindId, { hidden, order }))}
            onReset={() => setPrefs(withChoices(prefs, kindId, { hidden: null, order: null, widths: null }))}
          />
          <input
            type="search"
            value={filter}
            onChange={(e) => setFilter(e.target.value)}
            placeholder="Filter by name"
            aria-label="Filter by name"
            className={`${control} w-44 min-w-0 shrink sm:w-56`}
          />
        </div>
      </div>
      {noMetrics && hasUsage && workspace.show_usage && (
        <details className="border-b border-border px-4 py-2 text-sm text-muted sm:px-5">
          <summary className="cursor-pointer rounded">
            CPU and memory are not shown: this cluster has no metrics-server. <span className="font-medium text-accent">How to Add It</span>
          </summary>
          <div className="flex max-w-3xl flex-col gap-2 pb-1 pt-2">
            <p>Run this against the cluster. Usage appears here a minute or two later</p>
            <Terminal commands={[METRICS_SERVER]} />
          </div>
        </details>
      )}
      <div ref={scroller} onScroll={(e) => virtual && setView({ top: e.currentTarget.scrollTop, height: e.currentTarget.clientHeight })} className="min-h-0 flex-1 overflow-auto">
        {list.error && !list.data && <ErrorState title={`${kind.label} did not load`} error={list.error} onRetry={() => list.refetch()} />}
        {list.isPending && <SkeletonRows rows={10} className="p-6" />}
        {list.data && rows.length === 0 && (
          <EmptyState
            title={q ? "Nothing Matches" : `No ${kind.label} Here`}
            text={q ? `No ${kind.label.toLowerCase()} here has "${filter.trim()}" in its name` : namespace ? `The namespace ${namespace} has none` : "This cluster has none"}
            action={
              q ? (
                <button type="button" className={smallButton} onClick={() => setFilter("")}>
                  Clear the Filter
                </button>
              ) : namespace && onNamespace && allNamespaces ? (
                <button type="button" className={smallButton} onClick={() => onNamespace("")}>
                  Show All Namespaces
                </button>
              ) : undefined
            }
          />
        )}
        {list.data && rows.length > 0 && (
          <table className="w-full text-left text-sm" style={widthVariables(columnIds, widths)}>
            <thead className="group/head sticky top-0 z-10 border-b border-border bg-bg text-xs text-muted">
              <tr>
                {header("Name", list.data.columns[0]?.name ?? "Name", list.data.columns[0]?.description)}
                {visibleColumns.map((c) => header(c.id, c.label, c.title, c.numeric))}
                <Spare head />
                {investigable && <th className="w-24 px-4 py-2"><span className="sr-only">Actions</span></th>}
              </tr>
            </thead>
            <tbody className="divide-y divide-border/70">
              {virtual && first > 0 && <tr style={{ height: first * rowHeight }} aria-hidden="true" />}
              {drawn.map((row, i) => (
                <TableRow
                  key={rowKey(row)}
                  index={first + i}
                  tabbable={rowKey(row) === tabStop}
                  onFocus={() => setCursor(rowKey(row))}
                  onMove={moveTo}
                  page={page}
                  row={row}
                  columns={visibleColumns}
                  compact={compact}
                  active={selected?.name === row.name && selected.namespace === (row.namespace ?? null)}
                  onSelect={() => onSelect({ namespace: row.namespace, name: row.name })}
                  investigate={
                    investigable && row.namespace && failing(kind, row) && can("investigate", cluster, row.namespace)
                      ? `/doctor?${new URLSearchParams({ cluster, namespace: row.namespace, focus: `${kind.kind}/${row.namespace}/${row.name}` })}`
                      : null
                  }
                  showActions={investigable}
                />
              ))}
              {virtual && last < rows.length && <tr style={{ height: (rows.length - last) * rowHeight }} aria-hidden="true" />}
            </tbody>
          </table>
        )}
        {list.data?.truncated && (
          <p className="px-6 py-3 text-xs text-subtle">
            Showing the first {list.data.rows.length}. Pick a namespace to narrow the list.
          </p>
        )}
      </div>
    </div>
  );
}

/**
 * An empty column of a pixel. When every other column has a width of its own it takes the room
 * that is left; otherwise that room goes to the columns without one, as in any table.
 */
function Spare({ head = false }: { head?: boolean }) {
  const Cell = head ? "th" : "td";
  return (
    <Cell aria-hidden="true" className="p-0">
      <span className="block w-px" />
    </Cell>
  );
}

function TableRow({
  index,
  tabbable,
  onFocus,
  onMove,
  page,
  row,
  columns,
  compact,
  active,
  onSelect,
  investigate,
  showActions,
}: {
  /** Position in the whole (filtered, sorted) list, not only among the rows drawn. */
  index: number;
  tabbable: boolean;
  onFocus: () => void;
  onMove: (index: number) => void;
  /** Rows a Page Up or Page Down moves. */
  page: number;
  row: ResourceRow;
  columns: Column[];
  compact: boolean;
  active: boolean;
  onSelect: () => void;
  investigate: string | null;
  showActions: boolean;
}) {
  const pad = compact ? "py-1.5" : "py-2.5";
  // Enter or Space opens the row; the arrow keys, Page Up/Down, Home and End move between rows.
  // Keys pressed on a link or button inside the row are left to it.
  const onKeyDown = (e: React.KeyboardEvent<HTMLTableRowElement>) => {
    if (e.target !== e.currentTarget) return;
    const to =
      e.key === "ArrowDown"
        ? index + 1
        : e.key === "ArrowUp"
          ? index - 1
          : e.key === "PageDown"
            ? index + page
            : e.key === "PageUp"
              ? index - page
              : e.key === "Home"
                ? 0
                : e.key === "End"
                  ? Number.MAX_SAFE_INTEGER
                  : null;
    if (to !== null) {
      e.preventDefault();
      onMove(to);
    } else if (e.key === "Enter" || e.key === " ") {
      e.preventDefault();
      onSelect();
    }
  };
  return (
    <tr
      data-row={index}
      tabIndex={tabbable ? 0 : -1}
      aria-selected={active}
      onClick={onSelect}
      onFocus={(e) => e.target === e.currentTarget && onFocus()}
      onKeyDown={onKeyDown}
      className={`group cursor-pointer scroll-mt-9 transition-colors focus-visible:bg-surface-2 focus-visible:[outline-offset:-2px] ${active ? "bg-surface-2" : "hover:bg-surface"}`}
    >
      <td className={`truncate px-4 ${pad} font-medium sm:px-5`} style={cellWidth(0, 360)} title={row.name}>
        <span className="text-accent group-hover:underline">{row.name}</span>
      </td>
      {columns.map((c, i) => (
        <td key={c.id} className={`truncate px-4 ${pad} tabular-nums ${c.numeric ? "text-right" : ""}`} style={cellWidth(i + 1, 280)}>
          {c.render(row)}
        </td>
      ))}
      <Spare />
      {showActions && (
        <td className={`px-4 ${pad} text-right`}>
          {investigate && (
            <Link
              href={investigate}
              onClick={(e) => e.stopPropagation()}
              className="text-sm font-medium text-accent opacity-0 transition-opacity hover:underline focus-visible:opacity-100 group-focus-within:opacity-100 group-hover:opacity-100"
            >
              Investigate
            </Link>
          )}
        </td>
      )}
    </tr>
  );
}

/** Show, hide and reorder columns (saved per user and kind), and compact rows. Reset also forgets the widths. */
function ColumnMenu({
  columns,
  visible,
  compact,
  onCompact,
  onChange,
  onReset,
}: {
  columns: Column[];
  visible: string[];
  compact: boolean;
  onCompact: (v: boolean) => void;
  onChange: (hidden: string[], order: string[]) => void;
  onReset: () => void;
}) {
  const [open, setOpen] = useState(false);
  const ref = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!open) return;
    const close = (e: MouseEvent) => !ref.current?.contains(e.target as Node) && setOpen(false);
    const esc = (e: KeyboardEvent) => e.key === "Escape" && setOpen(false);
    document.addEventListener("mousedown", close);
    document.addEventListener("keydown", esc);
    return () => {
      document.removeEventListener("mousedown", close);
      document.removeEventListener("keydown", esc);
    };
  }, [open]);
  const ids = columns.map((c) => c.id);
  const hiddenOf = (show: string[]) => ids.filter((id) => !show.includes(id));
  const move = (id: string, by: number) => {
    const order = [...ids];
    const i = order.indexOf(id);
    const j = i + by;
    if (j < 0 || j >= order.length) return;
    [order[i], order[j]] = [order[j], order[i]];
    onChange(hiddenOf(visible), order);
  };

  return (
    <div ref={ref} className="relative">
      <button
        type="button"
        aria-expanded={open}
        onClick={() => setOpen(!open)}
        className="h-8 rounded-lg border border-control px-2.5 text-sm text-muted transition-colors hover:text-fg"
      >
        Columns
      </button>
      {open && (
        <div className="absolute right-0 top-full z-30 mt-1 flex w-64 flex-col rounded-lg border border-border bg-bg p-1.5 text-sm shadow-overlay">
          <ul className="flex max-h-80 flex-col overflow-y-auto">
            {columns.map((c, i) => {
              const on = visible.includes(c.id);
              return (
                <li key={c.id} className="flex items-center gap-2 rounded-md px-2 py-1.5 hover:bg-surface">
                  <label className="flex min-w-0 flex-1 cursor-pointer items-center gap-2">
                    <input
                      type="checkbox"
                      className="accent-[var(--accent)]"
                      checked={on}
                      onChange={() => onChange(hiddenOf(on ? visible.filter((v) => v !== c.id) : [...visible, c.id]), ids)}
                    />
                    <span className="truncate">{c.label}</span>
                  </label>
                  <button type="button" aria-label={`Move ${c.label} up`} disabled={i === 0} onClick={() => move(c.id, -1)} className="px-1 text-subtle hover:text-fg disabled:opacity-30">
                    ↑
                  </button>
                  <button type="button" aria-label={`Move ${c.label} down`} disabled={i === columns.length - 1} onClick={() => move(c.id, 1)} className="px-1 text-subtle hover:text-fg disabled:opacity-30">
                    ↓
                  </button>
                </li>
              );
            })}
          </ul>
          <div className="mt-1 flex items-center justify-between border-t border-border px-2 pt-2">
            <label className="flex cursor-pointer items-center gap-2 text-muted">
              <input type="checkbox" className="accent-[var(--accent)]" checked={compact} onChange={(e) => onCompact(e.target.checked)} />
              Compact rows
            </label>
            <button type="button" onClick={onReset} className="text-xs text-subtle hover:text-fg">
              Reset
            </button>
          </div>
        </div>
      )}
    </div>
  );
}
