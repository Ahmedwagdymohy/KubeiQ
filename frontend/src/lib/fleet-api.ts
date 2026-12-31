import { request, type Cluster } from "@/lib/api";

/** Fleet: questions asked of every cluster at once (search, inventory, compare). */

export type FleetHit = {
  cluster_id: string;
  cluster_name: string;
  group: string;
  version: string;
  resource: string;
  kind: string;
  namespace: string | null;
  name: string;
  created: string | null;
};

export type FleetClusterAnswer = {
  cluster_id: string;
  name: string;
  /** partial: some of it is missing (too slow, too many objects, a kind could not be read) */
  state: "ok" | "partial" | "failed";
  error: string | null;
  found: number;
};

export type FleetSearch = { hits: FleetHit[]; clusters: FleetClusterAnswer[]; truncated: boolean };

export type FleetQuery = { q: string; kind: string; namespace: string; label: string };

export type Addon = {
  id: string;
  name: string;
  slot: string;
  /** empty: found, but the version cannot be read from the image */
  versions: string[];
  where: string | null;
  note: string | null;
};

export type ClusterInventory = {
  cluster_id: string;
  name: string;
  method: Cluster["method"];
  reachable: boolean;
  error: string | null;
  version: string | null;
  provider: string | null;
  nodes: number | null;
  nodes_ready: number | null;
  /** null: not readable, or not the caller's to read */
  addons: Addon[] | null;
  /** false: part of the cluster could not be read, so a missing add-on is "not known" */
  complete: boolean;
  /** the caller reads only some namespaces of it */
  limited: boolean;
};

export type AddonSlot = { id: string; label: string };
export type Inventory = { slots: AddonSlot[]; clusters: ClusterInventory[] };

export type Difference = {
  area: string;
  what: string;
  left: string | null;
  right: string | null;
  only: "left" | "right" | null;
  hidden: boolean;
};

export type ObjectState = "same" | "different" | "only_left" | "only_right";
export type ObjectDiff = { kind: string; name: string; state: ObjectState; differences: Difference[]; more: number };
export type CompareSide = { cluster_id: string; cluster_name: string; namespace: string };
export type Comparison = {
  left: CompareSide;
  right: CompareSide;
  objects: ObjectDiff[];
  same: number;
  different: number;
  only_left: number;
  only_right: number;
  notes: string[];
};

export type CompareQuery = {
  left: string;
  right: string;
  namespace: string;
  rightNamespace: string;
  kind: string;
  name: string;
};

const query = (params: Record<string, string | boolean | undefined>) => {
  const q = new URLSearchParams();
  for (const [key, value] of Object.entries(params)) if (value) q.set(key, String(value));
  return q.toString();
};

export const fleetApi = {
  search: (wanted: FleetQuery, signal?: AbortSignal) => request<FleetSearch>(`/api/v1/fleet/search?${query(wanted)}`, { signal }),
  inventory: (fresh = false) => request<Inventory>(`/api/v1/fleet/inventory?${query({ fresh })}`),
  compare: (c: CompareQuery, signal?: AbortSignal) =>
    request<Comparison>(
      `/api/v1/fleet/compare?${query({ left: c.left, right: c.right, namespace: c.namespace, right_namespace: c.rightNamespace, kind: c.kind, name: c.name })}`,
      { signal },
    ),
};

/** The kinds the search covers, as its filter offers them. */
export const SEARCH_KINDS = [
  "Deployment",
  "StatefulSet",
  "DaemonSet",
  "CronJob",
  "Job",
  "Pod",
  "Service",
  "Ingress",
  "ConfigMap",
  "Secret",
  "PersistentVolumeClaim",
  "ServiceAccount",
  "HorizontalPodAutoscaler",
  "NetworkPolicy",
  "Namespace",
  "Node",
  "PersistentVolume",
  "CustomResourceDefinition",
];

/** Workloads that Compare can open on their own. */
export const COMPARABLE = new Set(["Deployment", "StatefulSet", "DaemonSet", "CronJob"]);

export type FleetView = "inventory" | "search" | "compare";

export function fleetHref(view: FleetView, params: Record<string, string | null | undefined> = {}): string {
  const q = new URLSearchParams({ view });
  for (const [key, value] of Object.entries(params)) if (value) q.set(key, value);
  return `/fleet?${q.toString()}`;
}

/** Cluster Manager, open on this object. */
export function objectHref(cluster: string, o: { group: string; version: string; resource: string; namespace: string | null; name: string }): string {
  const q = new URLSearchParams({ cluster, kind: `${o.group || "core"}/${o.version}/${o.resource}`, name: o.name });
  if (o.namespace) {
    q.set("in", o.namespace);
    q.set("namespace", o.namespace);
  }
  return `/manager?${q.toString()}`;
}
