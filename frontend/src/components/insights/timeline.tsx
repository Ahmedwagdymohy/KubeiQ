"use client";

import { keepPreviousData, useQuery } from "@tanstack/react-query";
import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { useMemo, useState } from "react";

import { openAssistant } from "@/components/assistant/assistant-panel";
import { Sheet } from "@/components/dialog";
import { CloseIcon, SparkleIcon } from "@/components/icons";
import { KindIcon } from "@/components/manager/kind-icons";
import { NamespacePicker } from "@/components/manager/namespace-picker";
import { ProductLink } from "@/components/shared/product-link";
import { useMediaQuery } from "@/components/shared/use-media-query";
import { useScopedClusters } from "@/components/shell/status-bar";
import { EmptyState, ErrorState, SkeletonRows } from "@/components/states";
import { TimeAgo } from "@/components/ui";
import { useAccess } from "@/hooks/use-access";
import { useLiveList } from "@/hooks/use-live-list";
import { useAllNamespaces, useMe } from "@/hooks/use-me";
import { useProducts } from "@/hooks/use-products";
import { api, watchUrl, type KindInfo, type TimelineItem } from "@/lib/api";
import { findResource } from "@/lib/navigation";

const EVENTS: KindInfo = { group: "", version: "v1", resource: "events", kind: "Event", label: "Events", namespaced: true, verbs: ["list", "watch"] };
const KINDS: Record<string, string> = {
  Pod: "core/v1/pods",
  Deployment: "apps/v1/deployments",
  StatefulSet: "apps/v1/statefulsets",
  DaemonSet: "apps/v1/daemonsets",
  ReplicaSet: "apps/v1/replicasets",
  Job: "batch/v1/jobs",
  CronJob: "batch/v1/cronjobs",
  Service: "core/v1/services",
  Node: "core/v1/nodes",
  PersistentVolumeClaim: "core/v1/persistentvolumeclaims",
  HorizontalPodAutoscaler: "autoscaling/v2/horizontalpodautoscalers",
  Ingress: "networking.k8s.io/v1/ingresses",
};

type EventType = "all" | "Warning" | "Normal";
type Source = "all" | "kubernetes" | "kubeiq";
const TYPES: [EventType, string][] = [["all", "All"], ["Warning", "Warnings"], ["Normal", "Normal"]];
const SOURCES: [Source, string][] = [["all", "All Sources"], ["kubernetes", "Kubernetes"], ["kubeiq", "KubeiQ"]];

/** The letters Kubernetes uses for generated name suffixes (no vowels, no 0, 1 or 3). */
const RAND = "[bcdfghjklmnpqrstvwxz2456789]";
const DEPLOYMENT_POD = new RegExp(`^(.+)-${RAND}{6,10}-${RAND}{5}$`);
const REPLICA_SET = new RegExp(`^(.+)-${RAND}{6,10}$`);
const GENERATED_POD = new RegExp(`^(.+)-${RAND}{5}$`);

/**
 * The workload an event is about: `payment-6858dfbd56-bv8fn` is the Deployment `payment`.
 * `known` is false when only the name could be shortened and the owner's kind is a guess.
 */
export function workloadOf(kind: string | null, name: string | null): { kind: string | null; name: string | null; known: boolean } {
  if (!kind || !name) return { kind, name, known: true };
  if (kind === "Pod") {
    const deployment = DEPLOYMENT_POD.exec(name);
    if (deployment) return { kind: "Deployment", name: deployment[1], known: true };
    const generated = GENERATED_POD.exec(name) ?? /^(.+)-\d+$/.exec(name);
    if (generated) return { kind, name: generated[1], known: false };
  }
  if (kind === "ReplicaSet") {
    const deployment = REPLICA_SET.exec(name);
    if (deployment) return { kind: "Deployment", name: deployment[1], known: true };
  }
  if (kind === "Job") {
    const cron = /^(.+)-\d{8,}$/.exec(name);
    if (cron) return { kind: "CronJob", name: cron[1], known: true };
  }
  return { kind, name, known: true };
}

const UID = "[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}";
const POD_REF = new RegExp(`_[a-z0-9.-]+\\(${UID}\\)`, "g");
const BARE_UID = new RegExp(`\\s*\\(${UID}\\)`, "g");

/** An event message without object UIDs: `pod_namespace(uid)` reads `pod`, `name (uid)` reads `name`. */
export function cleanMessage(message: string): string {
  return message.replace(POD_REF, "").replace(BARE_UID, "");
}

type Ref = { kind: string | null; name: string; count: number; last_seen: string | null };

/** The same thing happening to one workload, however many pods and repeats it took. */
type Group = {
  id: string;
  source: TimelineItem["source"];
  type: TimelineItem["type"];
  reason: string;
  message: string;
  kind: string | null;
  name: string | null;
  /** False when the workload's kind is a guess, so links go to the object the event names. */
  known: boolean;
  namespace: string | null;
  count: number;
  first_seen: string | null;
  last_seen: string | null;
  component: string | null;
  link: string | null;
  objects: Ref[];
};

const earlier = (a: string | null, b: string | null) => (!a ? b : !b ? a : a < b ? a : b);
const later = (a: string | null, b: string | null) => (!a ? b : !b ? a : a > b ? a : b);

/** Kubernetes events grouped per workload and reason, newest first; KubeiQ's entries stay single. */
export function groupEvents(items: TimelineItem[]): Group[] {
  const groups = new Map<string, Group>();
  for (const item of items) {
    const workload = item.source === "kubernetes" ? workloadOf(item.kind, item.name) : { kind: item.kind, name: item.name, known: true };
    const key = item.source === "kubernetes" && workload.name ? ["k8s", item.type, item.reason, item.namespace ?? "", workload.name].join("|") : item.id;
    const ref: Ref | null = item.name ? { kind: item.kind, name: item.name, count: item.count, last_seen: item.last_seen } : null;
    const group = groups.get(key);
    if (!group) {
      groups.set(key, {
        id: key,
        source: item.source,
        type: item.type,
        reason: item.reason,
        message: cleanMessage(item.message),
        kind: workload.kind,
        name: workload.name,
        known: workload.known,
        namespace: item.namespace,
        count: item.count,
        first_seen: item.first_seen,
        last_seen: item.last_seen,
        component: item.component,
        link: item.link,
        objects: ref ? [ref] : [],
      });
      continue;
    }
    group.count += item.count;
    group.first_seen = earlier(group.first_seen, item.first_seen);
    // The newest event speaks for the group.
    if (later(group.last_seen, item.last_seen) !== group.last_seen) {
      group.last_seen = item.last_seen;
      group.message = cleanMessage(item.message);
      group.component = item.component;
    }
    // One workload name can cover a Deployment's pods and a bare pod: keep the kind only if all agree.
    if (group.kind !== workload.kind) group.known = false;
    if (ref) {
      const same = group.objects.find((o) => o.kind === ref.kind && o.name === ref.name);
      if (same) {
        same.count += ref.count;
        same.last_seen = later(same.last_seen, ref.last_seen);
      } else group.objects.push(ref);
    }
  }
  const list = [...groups.values()];
  for (const g of list) g.objects.sort((a, b) => (b.last_seen ?? "").localeCompare(a.last_seen ?? ""));
  return list.sort((a, b) => (b.last_seen ?? "").localeCompare(a.last_seen ?? ""));
}

function managerHref(cluster: string, kind: string | null, name: string | null, namespace: string | null): string | null {
  const path = kind ? KINDS[kind] : null;
  if (!path || !name) return null;
  const q = new URLSearchParams({ cluster, kind: path, name });
  if (namespace) {
    q.set("in", namespace);
    q.set("namespace", namespace);
  }
  return `/manager?${q}`;
}

/** Where a group opens: its investigation, its workload, or the newest object when the kind is a guess. */
function groupHref(cluster: string, group: Group): string | null {
  if (group.link) return group.link;
  if (group.known) return managerHref(cluster, group.kind, group.name, group.namespace);
  const newest = group.objects[0];
  return newest ? managerHref(cluster, newest.kind, newest.name, group.namespace) : null;
}

const plural = (n: number, one: string, many = `${one}s`) => `${n.toLocaleString()} ${n === 1 ? one : many}`;

/** "3 pods" when one workload's event came from several objects. */
function spread(group: Group): string | null {
  if (group.objects.length < 2) return null;
  const kinds = new Set(group.objects.map((o) => o.kind));
  return plural(group.objects.length, kinds.size === 1 && group.objects[0].kind === "Pod" ? "pod" : "object");
}

function explain(group: Group) {
  const what = group.kind && group.name ? `${group.known ? group.kind : "workload"} ${group.namespace ? `${group.namespace}/` : ""}${group.name}` : "the cluster";
  openAssistant(`Explain this warning on ${what}: ${group.reason}: ${group.message}. What causes it and how do I fix it?`);
}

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
          className={`h-7 rounded-md px-2.5 text-sm ${value === id ? "bg-surface-2 font-medium text-fg" : "text-muted hover:text-fg"}`}
        >
          {text}
        </button>
      ))}
    </div>
  );
}

/**
 * What happened in the cluster: Kubernetes events (live), grouped per workload, and KubeiQ's own
 * entries (investigations, changes, connections), newest first. The filters live in the URL.
 */
export function Timeline() {
  const { current, clusters } = useScopedClusters();
  const cluster = current?.id ?? null;
  const params = useSearchParams();
  const type = (TYPES.find(([id]) => id === params.get("type"))?.[0] ?? "all") as EventType;
  const source = (SOURCES.find(([id]) => id === params.get("source"))?.[0] ?? "all") as Source;
  const namespace = params.get("namespace") ?? "";
  // The box keeps its own text so typing never waits for the URL; the URL follows it.
  const [text, setText] = useState(params.get("q") ?? "");
  // Filters are part of the link, without a navigation or a new history entry per keystroke.
  const setParams = (patch: Record<string, string>) => {
    const next = new URLSearchParams(window.location.search);
    for (const [key, value] of Object.entries(patch)) {
      if (value && value !== "all") next.set(key, value);
      else next.delete(key);
    }
    const query = next.toString();
    window.history.replaceState(null, "", query ? `?${query}` : window.location.pathname);
  };
  const [openId, setOpenId] = useState<string | null>(null);
  const beside = useMediaQuery("(min-width: 1024px)");
  const admin = useMe().data?.role === "admin";
  const allNamespaces = useAllNamespaces(cluster);
  const namespaces = useQuery({ queryKey: ["namespaces", cluster], queryFn: () => api.namespaces(cluster!), enabled: Boolean(cluster) });
  const key = ["timeline", cluster, namespace];
  // Cluster Manager serves the live stream; without it the list is read again every few seconds.
  const manager = useProducts().has("manager");
  const live = useLiveList(cluster && manager ? watchUrl(cluster, EVENTS, namespace || null) : null, key);
  const feed = useQuery({
    queryKey: key,
    queryFn: () => api.timeline(cluster!, namespace || null),
    enabled: Boolean(cluster),
    refetchInterval: live ? 30_000 : 10_000,
    placeholderData: keepPreviousData,
  });
  const q = text.trim().toLowerCase();
  const items = useMemo(
    () =>
      (feed.data ?? []).filter(
        (i) =>
          (type === "all" || i.type === type) &&
          (source === "all" || i.source === source) &&
          (!q || `${i.reason} ${i.message} ${i.kind ?? ""} ${i.name ?? ""} ${i.namespace ?? ""}`.toLowerCase().includes(q)),
      ),
    [feed.data, type, source, q],
  );
  const groups = useMemo(() => groupEvents(items), [items]);
  const warnings = useMemo(() => groupEvents((feed.data ?? []).filter((i) => i.type === "Warning")).length, [feed.data]);
  const filtered = type !== "all" || source !== "all" || q !== "";
  const open = groups.find((g) => g.id === openId) ?? null;
  const clear = () => {
    setText("");
    setParams({ type: "", source: "", q: "" });
  };

  return (
    <div className="flex min-h-0 flex-1">
      <div className="flex min-w-0 flex-1 flex-col">
        <div className="flex flex-col gap-4 border-b border-border px-4 py-4 sm:px-6">
          <div className="flex flex-wrap items-baseline gap-3">
            <h1 className="text-2xl font-semibold tracking-tight">Timeline</h1>
            {feed.data && (
              <span className={`text-sm ${warnings ? "text-warning" : "text-muted"}`}>{warnings ? plural(warnings, "warning") : "No warnings"}</span>
            )}
            {live && (
              <span className="flex items-center gap-1.5 text-xs text-muted">
                <span aria-hidden className="h-1.5 w-1.5 rounded-full bg-healthy" />
                Live
              </span>
            )}
          </div>
          <div className="-mx-4 flex flex-wrap items-center gap-2 border-y border-border px-4 py-1.5 sm:-mx-6 sm:px-6">
            <Segmented value={type} options={TYPES} onChange={(v) => setParams({ type: v })} label="Type" />
            <Segmented value={source} options={SOURCES} onChange={(v) => setParams({ source: v })} label="Source" />
            <NamespacePicker value={namespace} namespaces={namespaces.data ?? []} allowAll={allNamespaces} disabled={!cluster} onChange={(ns) => setParams({ namespace: ns })} />
            <input
              type="search"
              value={text}
              onChange={(e) => {
                setText(e.target.value);
                setParams({ q: e.target.value.trim() });
              }}
              placeholder="Search events"
              aria-label="Search events"
              className="h-8 w-56 rounded-lg border border-control bg-bg px-2.5 text-sm transition-colors placeholder:text-subtle focus:border-accent"
            />
          </div>
          {feed.data && items.length > 0 && <ActivityStrip items={items} now={feed.dataUpdatedAt} />}
        </div>
        <div className="min-h-0 flex-1 overflow-y-auto">
          {!cluster ? (
            clusters.isPending ? (
              <SkeletonRows rows={6} className="p-6" />
            ) : clusters.isError ? (
              <ErrorState title="The clusters did not load" error={clusters.error} onRetry={() => clusters.refetch()} />
            ) : (
              <EmptyState
                title="No Cluster to Show"
                text={admin ? "Connect a cluster to see what happens in it" : "Ask an admin to add a cluster to one of your projects"}
                action={
                  admin && (
                    <Link href="/settings#clusters" className="inline-flex h-9 items-center rounded-lg bg-accent px-4 text-sm font-semibold text-accent-ink hover:bg-accent-strong">
                      Connect a Cluster
                    </Link>
                  )
                }
              />
            )
          ) : !feed.data ? (
            feed.isError ? (
              <ErrorState title="The events did not load" error={feed.error} onRetry={() => feed.refetch()} />
            ) : (
              <SkeletonRows rows={8} className="p-6" />
            )
          ) : groups.length === 0 ? (
            <EmptyState
              title={filtered ? "Nothing matches these filters" : namespace ? `Nothing happened in ${namespace} lately` : "Nothing happened lately"}
              text={filtered ? undefined : "Kubernetes keeps events for about an hour. New ones appear here as they happen"}
              action={
                filtered ? (
                  <button type="button" onClick={clear} className="h-9 rounded-lg border border-control px-3.5 text-sm font-medium hover:bg-surface">
                    Clear Filters
                  </button>
                ) : namespace ? (
                  <button type="button" onClick={() => setParams({ namespace: "" })} className="h-9 rounded-lg border border-control px-3.5 text-sm font-medium hover:bg-surface">
                    Show All Namespaces
                  </button>
                ) : (
                  <button type="button" onClick={() => feed.refetch()} className="h-9 rounded-lg border border-control px-3.5 text-sm font-medium hover:bg-surface">
                    Refresh
                  </button>
                )
              }
            />
          ) : (
            <>
              {feed.isError && (
                <p role="alert" className="border-b border-border/70 px-4 py-2.5 text-sm text-danger sm:px-6">
                  Could not refresh: {feed.error.message}
                </p>
              )}
              <ul className="flex flex-col">
                {groups.map((group) => (
                  <Row key={group.id} group={group} cluster={cluster} active={open?.id === group.id} onOpen={() => setOpenId(group.id)} />
                ))}
              </ul>
            </>
          )}
        </div>
      </div>
      {open && cluster && beside && (
        <aside className="flex w-[400px] shrink-0 flex-col gap-4 overflow-y-auto border-l border-border p-6">
          <div className="flex items-start gap-3">
            <h2 className="flex-1 font-semibold">{open.reason}</h2>
            <button type="button" onClick={() => setOpenId(null)} aria-label="Close details" className="rounded p-1 text-subtle hover:bg-surface-2 hover:text-fg">
              <CloseIcon />
            </button>
          </div>
          <Details group={open} cluster={cluster} />
        </aside>
      )}
      {open && cluster && !beside && (
        <Sheet title={open.reason} onClose={() => setOpenId(null)}>
          <div className="flex flex-col gap-4 p-4">
            <Details group={open} cluster={cluster} />
          </div>
        </Sheet>
      )}
    </div>
  );
}

const WINDOWS: [hours: number, label: string][] = [[1, "hour"], [6, "6 hours"], [24, "24 hours"]];
const BUCKETS = 36;

/**
 * A thin strip of when things were happening: one bar per slice of time, as tall as the number
 * of events active in it (an event that keeps repeating is active from first to last seen),
 * warnings on top in amber. The window grows from one hour to a day to fit what is listed.
 */
function ActivityStrip({ items, now }: { items: TimelineItem[]; now: number }) {
  const spans = items
    .map((i) => ({ warning: i.type === "Warning", end: i.last_seen ? new Date(i.last_seen).getTime() : NaN, start: new Date(i.first_seen ?? i.last_seen ?? "").getTime() }))
    .filter((s) => !Number.isNaN(s.end))
    .map((s) => ({ ...s, start: Number.isNaN(s.start) ? s.end : Math.min(s.start, s.end) }));
  if (spans.length === 0) return null;
  const oldest = Math.min(...spans.map((s) => s.end));
  const [hours, label] = WINDOWS.find(([h]) => now - oldest <= h * 3_600_000) ?? WINDOWS[WINDOWS.length - 1];
  const size = (hours * 3_600_000) / BUCKETS;
  const from = now - hours * 3_600_000;
  const buckets = Array.from({ length: BUCKETS }, (_, i) => {
    const start = from + i * size;
    const active = spans.filter((s) => s.end >= start && s.start < start + size);
    const warning = active.filter((s) => s.warning).length;
    return { start, warning, normal: active.length - warning };
  });
  const most = Math.max(1, ...buckets.map((b) => b.warning + b.normal));
  const clock = (t: number) => new Date(t).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
  const busiest = buckets.reduce((a, b) => (b.warning > a.warning ? b : a));
  const summary = `Events over the last ${label}. ${busiest.warning ? `Most warnings around ${clock(busiest.start)}: ${busiest.warning}` : "No warnings"}`;

  return (
    <div className="flex flex-col gap-1">
      <div role="img" aria-label={summary} className="flex h-9 items-end gap-px">
        {buckets.map((b) => {
          const total = b.warning + b.normal;
          return (
            <span
              key={b.start}
              title={`${clock(b.start)} to ${clock(b.start + size)}: ${total ? `${plural(b.warning, "warning")}, ${b.normal.toLocaleString()} normal` : "nothing"}`}
              className="flex h-full min-w-0 flex-1 flex-col justify-end"
            >
              {total === 0 ? (
                <span className="h-px bg-border" />
              ) : (
                <>
                  {b.warning > 0 && <span className="rounded-t-[2px] bg-warning" style={{ height: `${Math.max(8, (100 * b.warning) / most)}%` }} />}
                  {b.normal > 0 && <span className={`bg-control ${b.warning ? "" : "rounded-t-[2px]"}`} style={{ height: `${Math.max(8, (100 * b.normal) / most)}%` }} />}
                </>
              )}
            </span>
          );
        })}
      </div>
      <div className="flex items-center justify-between text-[11px] tabular-nums text-subtle">
        <span>{clock(from)}</span>
        <span className="flex items-center gap-3">
          <span className="flex items-center gap-1.5">
            <span aria-hidden className="h-2 w-2 rounded-[2px] bg-warning" />
            Warnings
          </span>
          <span className="flex items-center gap-1.5">
            <span aria-hidden className="h-2 w-2 rounded-[2px] bg-control" />
            Normal
          </span>
        </span>
        <span>Now</span>
      </div>
    </div>
  );
}

function Row({ group, cluster, active, onOpen }: { group: Group; cluster: string; active: boolean; onOpen: () => void }) {
  const canAsk = useAccess().can("investigate", cluster, group.namespace);
  const href = groupHref(cluster, group);
  const resource = group.known && group.kind ? findResource(KINDS[group.kind] ?? null)?.item.resource : undefined;
  const pods = spread(group);
  const warning = group.type === "Warning";
  return (
    <li className={`group flex gap-3 border-b border-border/70 px-4 py-3 transition-colors sm:px-6 ${active ? "bg-surface-2" : "hover:bg-surface"}`}>
      <span
        role="img"
        aria-label={warning ? "Warning" : group.source === "kubeiq" ? "KubeiQ" : "Normal"}
        className={`mt-1.5 h-2 w-2 shrink-0 ${warning ? "rounded-[2px] bg-warning" : group.source === "kubeiq" ? "rounded-full bg-accent" : "rounded-full bg-subtle"}`}
      />
      <button type="button" onClick={onOpen} className="flex min-w-0 flex-1 flex-col gap-0.5 rounded text-left">
        <span className="flex min-w-0 flex-wrap items-baseline gap-x-2">
          <span className={`font-medium ${warning ? "text-warning" : ""}`}>{group.reason}</span>
          {group.name && (
            <span className="flex min-w-0 items-center gap-1 truncate font-mono text-xs text-muted">
              {resource && <KindIcon resource={resource} width={12} height={12} />}
              {group.namespace ? `${group.namespace}/` : ""}
              {group.name}
            </span>
          )}
        </span>
        <span className="line-clamp-2 text-sm text-muted">{group.message}</span>
        <span className="flex flex-wrap gap-x-1 text-xs text-subtle">
          {[
            group.count > 1 ? `${group.count.toLocaleString()} times` : null,
            pods,
            group.source === "kubeiq" ? `KubeiQ${group.component ? `, ${group.component}` : ""}` : group.component,
          ]
            .filter(Boolean)
            .join(" · ")}
          {group.count > 1 && group.first_seen && (
            <span>
              · since <TimeAgo value={group.first_seen} />
            </span>
          )}
        </span>
      </button>
      <div className="flex shrink-0 flex-col items-end gap-1.5">
        <TimeAgo value={group.last_seen} className="text-xs tabular-nums text-subtle" />
        <span className="flex items-center gap-3 opacity-100 sm:opacity-0 sm:focus-within:opacity-100 sm:group-focus-within:opacity-100 sm:group-hover:opacity-100">
          {warning && canAsk && group.source === "kubernetes" && (
            <button type="button" onClick={() => explain(group)} className="flex items-center gap-1 rounded text-sm font-medium text-accent hover:underline">
              <SparkleIcon width={13} height={13} />
              Explain
            </button>
          )}
          {href && (
            <ProductLink href={href} className="rounded text-sm text-muted hover:text-fg">
              Open
            </ProductLink>
          )}
        </span>
      </div>
    </li>
  );
}

function Details({ group, cluster }: { group: Group; cluster: string }) {
  const canAsk = useAccess().can("investigate", cluster, group.namespace);
  const href = groupHref(cluster, group);
  const rows: [string, React.ReactNode][] = [
    ["Type", group.type],
    ["Source", group.source === "kubeiq" ? `KubeiQ${group.component ? `, ${group.component}` : ""}` : (group.component ?? "Kubernetes")],
    [group.known && group.kind ? group.kind : "Workload", group.name],
    ["Namespace", group.namespace],
    ["Happened", group.count > 1 ? `${group.count.toLocaleString()} times` : "Once"],
    ["First seen", group.first_seen && <TimeAgo value={group.first_seen} />],
    ["Last seen", group.last_seen && <TimeAgo value={group.last_seen} />],
  ];
  const several = group.objects.length > 1;
  return (
    <>
      <p className="whitespace-pre-wrap break-words text-sm">{group.message}</p>
      <dl className="grid grid-cols-[auto_minmax(0,1fr)] gap-x-6 gap-y-2 text-sm">
        {rows
          .filter(([, v]) => v)
          .map(([k, v]) => (
            <div key={k} className="contents">
              <dt className="text-subtle">{k}</dt>
              <dd className="break-words">{v}</dd>
            </div>
          ))}
      </dl>
      {several && (
        <div className="flex flex-col gap-1.5">
          <h3 className="text-sm font-medium">{spread(group)}</h3>
          <ul className="flex flex-col divide-y divide-border/70 rounded-lg border border-border">
            {group.objects.map((o) => {
              const to = managerHref(cluster, o.kind, o.name, group.namespace);
              return (
                <li key={`${o.kind}/${o.name}`} className="flex items-center gap-3 px-3 py-2 text-sm">
                  <ProductLink href={to} plain="min-w-0 flex-1 truncate font-mono text-[13px]" className="min-w-0 flex-1 truncate font-mono text-[13px] hover:underline">
                    {o.name}
                  </ProductLink>
                  <span className="shrink-0 text-xs tabular-nums text-subtle">{o.count.toLocaleString()}×</span>
                  <TimeAgo value={o.last_seen} className="w-14 shrink-0 text-right text-xs tabular-nums text-subtle" />
                </li>
              );
            })}
          </ul>
        </div>
      )}
      <div className="flex flex-wrap gap-2">
        {group.type === "Warning" && canAsk && group.source === "kubernetes" && (
          <button type="button" onClick={() => explain(group)} className="inline-flex h-9 items-center gap-1.5 rounded-lg bg-accent px-3.5 text-sm font-semibold text-accent-ink hover:bg-accent-strong">
            <SparkleIcon width={14} height={14} />
            Explain
          </button>
        )}
        {href && (
          <ProductLink href={href} className="inline-flex h-9 items-center rounded-lg border border-control px-3.5 text-sm font-medium hover:bg-surface">
            {group.link ? "Open Investigation" : group.known && group.kind ? `Open ${group.kind}` : "Open Object"}
          </ProductLink>
        )}
      </div>
    </>
  );
}
