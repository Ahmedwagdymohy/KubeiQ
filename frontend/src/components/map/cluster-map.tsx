"use client";

import { keepPreviousData, useQuery } from "@tanstack/react-query";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { useEffect, useMemo, useState } from "react";

import { useHydrated } from "@/hooks/use-hydrated";

import { Sheet } from "@/components/dialog";
import { NamespacePicker } from "@/components/shared/namespace-picker";
import { DetailsPanel } from "@/components/map/details-panel";
import { MapCanvas, type Centre } from "@/components/map/map-canvas";
import { MapContext } from "@/components/map/map-context";
import { control, secondaryButton } from "@/components/settings/fields";
import { useMediaQuery } from "@/components/shared/use-media-query";
import { EmptyState, ErrorState, Skeleton } from "@/components/states";
import { Dot, PageHeader, Spinner } from "@/components/ui";
import { healthLabel } from "@/hooks/use-cluster-health";
import { useAllNamespaces, useMe } from "@/hooks/use-me";
import { api, type ClusterMap, type NetworkCoverage } from "@/lib/api";
import { resolveCluster, setClusterScope, useClusterPicked, useClusterScope } from "@/lib/scope";
import {
  canExpand,
  collapseGraph,
  drawingKey,
  getMainNode,
  groupGraph,
  omittedFrom,
  pathTo,
  resourceAt,
  type GraphNode,
  type GroupBy,
} from "@/lib/map/graph";
import { mapUrl, type MapView } from "@/lib/map/links";
import { coverageById, TRAFFIC } from "@/lib/network";
import { exactTime } from "@/lib/time";

const REFRESH_MS = 10_000;
/** From this many objects the map opens grouped by namespace and refreshes less often. */
const LARGE = 1000;
const LARGE_REFRESH_MS = 30_000;
/** The address follows the view a moment later, so typing in the search box is not a navigation per key. */
const URL_DELAY_MS = 250;

const GROUPS: { by: GroupBy; label: string }[] = [
  { by: "app", label: "App" },
  { by: "namespace", label: "Namespace" },
  { by: "node", label: "Node" },
  { by: "instance", label: "App label" },
];

function Toggle({ on, onClick, disabled, title, children }: { on: boolean; onClick: () => void; disabled?: boolean; title?: string; children: string }) {
  return (
    <button
      type="button"
      aria-pressed={on}
      disabled={disabled}
      title={title}
      onClick={onClick}
      className={`h-8 rounded-lg border px-3 text-sm transition-colors disabled:cursor-not-allowed disabled:opacity-50 ${
        on
          ? "border-control bg-surface-2 font-medium text-fg"
          : "border-control bg-bg text-muted hover:bg-surface hover:text-fg"
      }`}
    >
      {children}
    </button>
  );
}

const plural = (n: number, one: string, many: string) => `${n} ${n === 1 ? one : many}`;

/**
 * The verdict: workloads, as on Overview and in the status bar ("9 failing of 25 workloads").
 * The objects drawn on the map are a second, smaller figure. An older server sends no workloads;
 * then the objects are all there is to say.
 */
function Verdict({ map }: { map: ClusterMap }) {
  const affected = map.counts.error + map.counts.warning;
  const w = map.workloads;
  if (!w) {
    return (
      <span className="flex items-center gap-2">
        <Dot tone={map.counts.error ? "critical" : map.counts.warning ? "warning" : "healthy"} />
        {affected ? `${plural(affected, "object", "objects")} affected` : `${plural(map.counts.healthy, "object", "objects")} healthy`}
      </span>
    );
  }
  const unhealthy = w.failing + w.degraded;
  return (
    <>
      <span className="flex items-center gap-2 text-fg">
        <Dot tone={w.failing ? "critical" : w.degraded ? "warning" : "healthy"} />
        {unhealthy ? `${healthLabel(w)} of ${plural(w.total, "workload", "workloads")}` : w.total ? `${healthLabel(w)} · ${plural(w.total, "workload", "workloads")}` : healthLabel(w)}
      </span>
      {affected > 0 && <span className="text-subtle">{plural(affected, "object", "objects")} affected</span>}
    </>
  );
}

/** "Updated 10s ago", counting up between refreshes. The map is polled, so it is not called live. */
function UpdatedAgo({ at, fetching, failed }: { at: number; fetching: boolean; failed: boolean }) {
  // null until the first tick: the server and the first client render must agree.
  const [now, setNow] = useState<number | null>(null);
  useEffect(() => {
    const timer = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(timer);
  }, []);
  if (!at) return null;
  const seconds = now === null ? 0 : Math.max(0, Math.round((now - at) / 1000));
  const ago = seconds < 5 ? "just now" : seconds < 60 ? `${seconds}s ago` : `${Math.floor(seconds / 60)}m ago`;
  return (
    <span className={`flex items-center gap-2 tabular-nums ${failed ? "text-warning" : "text-subtle"}`} title={now === null ? undefined : exactTime(at)}>
      {fetching ? <Spinner /> : <span aria-hidden className={`h-2 w-2 rounded-full ${failed ? "bg-warning" : "bg-subtle"}`} />}
      {failed ? `Not refreshing · updated ${ago}` : `Updated ${ago}`}
    </span>
  );
}

/** The Network layer in one line: how much is open, and what makes that less than certain. */
function NetworkNote({ coverage, loading, error }: { coverage?: NetworkCoverage; loading: boolean; error: Error | null }) {
  const row = "flex flex-wrap items-center gap-x-4 gap-y-1 border-b border-border px-5 py-2 text-sm text-muted";
  if (error && !coverage) return <p role="alert" className={`${row} text-danger`}>The network layer did not load: {error.message}</p>;
  if (loading || !coverage) return <p role="status" className={row}>Reading network policies</p>;
  const open = coverage.workloads.filter((w) => TRAFFIC[w.ingress.state].tone === "warning").length;
  const notes = [coverage.enforcement_note, ...coverage.missing].filter(Boolean);
  return (
    <div role="status" className={row}>
      <span className={open ? "text-warning" : "text-fg"}>
        {coverage.workloads.length === 0
          ? "No workloads here"
          : open
            ? `${open} of ${plural(coverage.workloads.length, "workload", "workloads")} open to all incoming traffic`
            : "No workload is known to be open to all incoming traffic"}
      </span>
      {notes.map((note) => (
        <span key={note} className="text-subtle">
          {note}
        </span>
      ))}
    </div>
  );
}

function MapSkeleton() {
  return (
    <div role="status" aria-label="Loading the map" className="grid grid-cols-2 gap-6 p-8 sm:grid-cols-3 lg:grid-cols-4">
      {Array.from({ length: 8 }, (_, i) => (
        <Skeleton key={i} className="h-[70px] w-full rounded-[10px]" />
      ))}
    </div>
  );
}

/** What a group on the path is called: its label, or its main object's name. */
const nameOf = (group: GraphNode) => group.group?.label ?? getMainNode(group.nodes ?? [])?.resource?.name ?? group.id;

function viewOf(params: URLSearchParams): MapView {
  const group = GROUPS.find((g) => g.by === params.get("group"))?.by ?? null;
  return {
    group,
    cluster: params.get("cluster"),
    namespace: params.get("namespace") ?? "",
    // `focus` is accepted too: other products use it for "this object".
    select: params.get("select") ?? params.get("focus"),
    q: params.get("q") ?? "",
    problems: params.get("problems") === "1",
    expand: params.get("expand") === "1",
    network: params.get("layer") === "network",
  };
}

export function ClusterMapView() {
  const params = useSearchParams();
  const router = useRouter();
  const me = useMe();
  const clusters = useQuery({ queryKey: ["clusters"], queryFn: api.clusters });
  const linked = viewOf(params);
  const [chosen, setChosen] = useState<string | null>(linked.cluster);
  const [namespace, setNamespace] = useState(linked.namespace);
  const [selectedId, setSelectedId] = useState<string | null>(linked.select);
  const [problemsOnly, setProblemsOnly] = useState(linked.problems);
  const [expandAll, setExpandAll] = useState(linked.expand);
  const [showNetwork, setShowNetwork] = useState(Boolean(linked.network));
  const [query, setQuery] = useState(linked.q);
  const [chosenGroup, setChosenGroup] = useState<GroupBy | null>(linked.group);
  // A link that names an object (Cluster Manager's "Show on Map") selects and centres it.
  const [centre, setCentre] = useState<Centre | null>(linked.select ? { id: linked.select, n: 1 } : null);
  const wide = useMediaQuery("(min-width: 768px)");
  const hydrated = useHydrated();

  const focusOn = (id: string) => {
    setSelectedId(id);
    setCentre((c) => ({ id, n: (c?.n ?? 0) + 1 }));
  };

  // Follow the address when it changes from outside (a link while the Map is open), but not when
  // it is only catching up with what this page wrote.
  const linkedUrl = mapUrl(linked);
  const [seenUrl, setSeenUrl] = useState(linkedUrl);
  const [writtenUrl, setWrittenUrl] = useState<string | null>(null);
  if (linkedUrl !== seenUrl) {
    setSeenUrl(linkedUrl);
    if (linkedUrl !== writtenUrl) {
      if (linked.cluster && linked.cluster !== chosen) setChosen(linked.cluster);
      setNamespace(linked.namespace);
      setQuery(linked.q);
      setProblemsOnly(linked.problems);
      setExpandAll(linked.expand);
      setChosenGroup(linked.group);
      setShowNetwork(Boolean(linked.network));
      setSelectedId(linked.select);
      if (linked.select) setCentre((c) => ({ id: linked.select!, n: (c?.n ?? 0) + 1 }));
    }
  }

  const scoped = useClusterScope();
  const cluster = chosen ?? resolveCluster(clusters.data, scoped);

  // A ?cluster= link puts that cluster in scope for the other products too.
  useEffect(() => {
    const linked = params.get("cluster");
    if (linked) setClusterScope(linked, false);
  }, [params]);
  const namespaces = useQuery({
    queryKey: ["namespaces", cluster],
    queryFn: () => api.namespaces(cluster!),
    enabled: Boolean(cluster),
  });
  const allNamespaces = useAllNamespaces(cluster);
  // Users limited to some namespaces start with their first one instead of "All namespaces".
  const scope = allNamespaces ? namespace : namespace || (namespaces.data?.[0] ?? "");
  const canLoad = allNamespaces || Boolean(scope);
  const map = useQuery({
    queryKey: ["map", cluster, scope],
    queryFn: () => api.map(cluster!, scope || null),
    enabled: Boolean(cluster) && canLoad,
    refetchInterval: (q) => ((q.state.data?.nodes.length ?? 0) > LARGE ? LARGE_REFRESH_MS : REFRESH_MS),
    placeholderData: keepPreviousData,
  });

  // A layer over the same map, read only while it is on.
  const network = useQuery({
    queryKey: ["map-network", cluster, scope],
    queryFn: () => api.mapNetwork(cluster!, scope || null),
    enabled: Boolean(cluster) && canLoad && showNetwork,
    refetchInterval: LARGE_REFRESH_MS,
  });
  const coverage = useMemo(
    () => (showNetwork && network.data ? coverageById(network.data.workloads) : null),
    [showNetwork, network.data],
  );

  // The address carries the whole view: cluster, namespace, selection, search and the filters.
  const url = mapUrl({ cluster, namespace: scope, select: selectedId, q: query, problems: problemsOnly, expand: expandAll, group: chosenGroup, network: showNetwork });
  useEffect(() => {
    if (!cluster || url === linkedUrl) return;
    const timer = setTimeout(() => {
      setWrittenUrl(url);
      router.replace(url, { scroll: false });
    }, URL_DELAY_MS);
    return () => clearTimeout(timer);
  }, [url, linkedUrl, cluster, router]);

  useClusterPicked((id) => {
    setChosen(id);
    setNamespace("");
    setSelectedId(null);
  });

  const pickNamespace = (ns: string) => {
    setNamespace(ns);
    setSelectedId(null);
  };

  const pickGroup = (by: GroupBy) => {
    setChosenGroup(by);
    setSelectedId(null);
  };

  // A whole large cluster opens as its namespaces; one namespace, or a small cluster, as its apps.
  const everywhere = Boolean(map.data && !map.data.namespace);
  const large = (map.data?.nodes.length ?? 0) > LARGE;
  const wanted = chosenGroup ?? (everywhere && large ? "namespace" : "app");
  const groupBy = wanted === "namespace" && !everywhere ? "app" : wanted;

  const grouped = useMemo(
    () => (map.data ? groupGraph(map.data.nodes, map.data.edges, { problemsOnly, query }, groupBy) : null),
    [map.data, problemsOnly, query, groupBy],
  );
  const graph = useMemo(
    () => (grouped ? collapseGraph(grouped, { selectedId, expandAll }) : null),
    [grouped, selectedId, expandAll],
  );
  const path = useMemo(() => (grouped && selectedId ? pathTo(grouped, selectedId) : []), [grouped, selectedId]);
  const focusGroup = path.at(-1);
  const omitted = useMemo(() => (graph ? omittedFrom(graph) : { omitted: 0, of: 0 }), [graph]);
  const expandable = grouped ? canExpand(focusGroup ?? grouped) : true;

  // The view is fitted only when the set of things on the map changes: another cluster or
  // namespace (of the data drawn, not of the pickers, which change before the data arrives), a
  // filter, or stepping into a group. A refresh keeps zoom and pan.
  const fitKey = map.data
    ? [map.data.cluster_id, map.data.namespace ?? "", problemsOnly, query.trim().toLowerCase(), expandAll, groupBy, focusGroup?.id ?? ""].join("#")
    : "";
  // Layout only re-runs when what is drawn changes, not on every identical refresh.
  const layoutKey = useMemo(() => (graph ? `${fitKey}#${drawingKey(graph)}` : ""), [graph, fitKey]);

  // An object shared by several apps (a network policy) is drawn in each: its copies open it too.
  const selected = useMemo(() => {
    if (!selectedId || !map.data) return null;
    return map.data.nodes.find((n) => n.id === selectedId) ?? (grouped && resourceAt(grouped, selectedId)) ?? null;
  }, [selectedId, map.data, grouped]);
  const missing = Boolean(selectedId && map.data && !map.isPlaceholderData && !selected && !focusGroup);
  const admin = me.data?.role === "admin";
  const filtered = problemsOnly || Boolean(query.trim());
  const close = () => setSelectedId(null);

  // The server sent the skeleton; show the same until hydration is over (see useHydrated).
  if (!hydrated || clusters.isPending) return <MapSkeleton />;
  if (clusters.error) return <ErrorState title="Your clusters did not load" error={clusters.error} onRetry={() => clusters.refetch()} className="flex-1" />;
  if (!cluster)
    return (
      <EmptyState
        className="flex-1"
        title="No Cluster Connected"
        text={admin ? "Connect a cluster and the Map draws its workloads and how they depend on each other" : "Ask an admin to connect a cluster or add you to a project"}
        action={
          admin && (
            <Link href="/settings#clusters" className={secondaryButton}>
              Connect a Cluster
            </Link>
          )
        }
      />
    );

  return (
    <div className="flex h-full min-h-0 flex-1 flex-col">
      <div className="px-4 pb-4 pt-4 sm:px-6 sm:pt-6">
        <PageHeader
          title="Map"
          subline={
            map.data && !map.isPlaceholderData ? (
              <span className="flex flex-wrap items-center gap-x-3">
                <Verdict map={map.data} />
              </span>
            ) : (
              "What runs here and what it depends on"
            )
          }
        />
      </div>
      <div className="flex flex-wrap items-center gap-2 border-y border-border px-4 py-1.5 sm:px-6">
        <NamespacePicker value={scope} namespaces={namespaces.data ?? []} allowAll={allNamespaces} loading={namespaces.isPending} onChange={pickNamespace} />
        <input
          type="search"
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          placeholder="Search resources"
          aria-label="Search resources"
          className={`${control} w-48`}
        />
        <Toggle on={problemsOnly} onClick={() => setProblemsOnly((v) => !v)}>
          Problems Only
        </Toggle>
        <Toggle
          on={expandAll && expandable}
          disabled={!expandable}
          title={expandable ? undefined : "Too many objects to draw at once. Open a group first"}
          onClick={() => setExpandAll((v) => !v)}
        >
          Expand All
        </Toggle>
        <Toggle on={showNetwork} onClick={() => setShowNetwork((v) => !v)} title="Show what limits each workload's traffic">
          Network
        </Toggle>
        <label className="flex items-center gap-2 text-sm text-muted">
          Group by
          <select value={groupBy} onChange={(e) => pickGroup(e.target.value as GroupBy)} className={`${control} h-8 py-0`}>
            {GROUPS.filter((g) => g.by !== "namespace" || everywhere).map((g) => (
              <option key={g.by} value={g.by}>
                {g.label}
              </option>
            ))}
          </select>
        </label>
        <div className="ml-auto flex flex-wrap items-center gap-x-4 gap-y-1 text-sm text-muted">
          <UpdatedAgo at={map.dataUpdatedAt} fetching={map.isFetching} failed={map.isRefetchError} />
        </div>
      </div>
      {showNetwork && <NetworkNote coverage={network.data} loading={network.isPending} error={network.error} />}
      {omitted.omitted > 0 && (
        <p role="status" className="border-b border-border px-5 py-2 text-sm text-muted">
          Showing {(omitted.of - omitted.omitted).toLocaleString()} of {omitted.of.toLocaleString()}, the ones with problems first. Search or open a group to see the rest
        </p>
      )}

      <div className="relative flex min-h-0 flex-1">
        <div className="relative min-w-0 flex-1">
          <div className="absolute left-4 top-4 z-10 flex max-w-[calc(100%-2rem)] flex-col items-start gap-2">
            {path.length > 0 && (
              <nav aria-label="Where you are on the map" className="flex flex-wrap items-center gap-1.5 rounded-lg border border-border bg-bg px-3 py-1.5 text-sm text-muted shadow-sm">
                <button type="button" onClick={close} className="transition-colors hover:text-fg">
                  ← All Resources
                </button>
                {path.map((group, i) => (
                  <span key={group.id} className="flex min-w-0 items-center gap-1.5">
                    <span className="text-subtle">/</span>
                    {i === path.length - 1 ? (
                      <span className="break-all text-fg">{nameOf(group)}</span>
                    ) : (
                      <button type="button" onClick={() => setSelectedId(group.id)} className="break-all transition-colors hover:text-fg">
                        {nameOf(group)}
                      </button>
                    )}
                  </span>
                ))}
              </nav>
            )}
            {missing && (
              <p role="status" className="flex items-center gap-3 rounded-lg border border-border bg-bg px-3 py-1.5 text-sm text-muted shadow-sm">
                <span className="min-w-0 break-all">
                  <span className="font-mono text-[13px] text-fg">{selectedId}</span> is not on this map
                </span>
                <button type="button" onClick={close} className="shrink-0 font-medium text-accent hover:underline">
                  Dismiss
                </button>
              </p>
            )}
          </div>
          {!map.data && !map.error && (canLoad || namespaces.isPending) && <MapSkeleton />}
          {!map.data && !canLoad && namespaces.error && (
            <ErrorState title="The namespaces did not load" error={namespaces.error} onRetry={() => namespaces.refetch()} className="h-full" />
          )}
          {!map.data && !canLoad && namespaces.data && (
            <EmptyState className="h-full" title="No Namespace to Show" text="No namespace of this cluster is shared with you. Ask an admin to add one to your project" />
          )}
          {map.error && !map.data && <ErrorState title="The map did not load" error={map.error} onRetry={() => map.refetch()} className="h-full" />}
          {map.data && map.data.nodes.length === 0 && (
            <EmptyState
              className="h-full"
              title={scope ? `Nothing Runs in ${scope}` : "Nothing Runs in This Cluster Yet"}
              text={scope ? "This namespace has no workloads, services or volumes to draw" : "Deploy a workload and it shows up here with what it depends on"}
              action={
                scope && allNamespaces ? (
                  <button type="button" className={secondaryButton} onClick={() => pickNamespace("")}>
                    Show All Namespaces
                  </button>
                ) : undefined
              }
            />
          )}
          {map.data && map.data.nodes.length > 0 && graph && graph.nodes?.length === 0 && (
            <EmptyState
              className="h-full"
              title={query.trim() ? "No Resources Match" : "No Problems Here"}
              text={query.trim() ? `Nothing on this map is called "${query.trim()}"${problemsOnly ? " and has a problem" : ""}` : "Everything on this map is healthy"}
              action={
                filtered ? (
                  <button
                    type="button"
                    className={secondaryButton}
                    onClick={() => {
                      setQuery("");
                      setProblemsOnly(false);
                    }}
                  >
                    Show Everything
                  </button>
                ) : undefined
              }
            />
          )}
          {graph && (graph.nodes?.length ?? 0) > 0 && (
            <MapContext.Provider value={{ selectedId, select: setSelectedId, coverage }}>
              <MapCanvas graph={graph} layoutKey={layoutKey} fitKey={fitKey} centre={centre} />
            </MapContext.Provider>
          )}
        </div>
        {selected && map.data && wide && (
          <div className="w-[400px] shrink-0">
            <DetailsPanel node={selected} map={map.data} onSelect={focusOn} onClose={close} coverage={coverage?.get(selected.id)} />
          </div>
        )}
        {selected && map.data && !wide && (
          <Sheet title={selected.name} onClose={close}>
            <DetailsPanel node={selected} map={map.data} onSelect={focusOn} onClose={close} coverage={coverage?.get(selected.id)} bare />
          </Sheet>
        )}
      </div>
    </div>
  );
}
