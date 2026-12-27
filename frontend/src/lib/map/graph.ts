/*
 * Copyright 2025 The Kubernetes Authors
 *
 * Licensed under the Apache License, Version 2.0 (the "License");
 * you may not use this file except in compliance with the License.
 * You may obtain a copy of the License at
 *
 * http://www.apache.org/licenses/LICENSE-2.0
 *
 * Unless required by applicable law or agreed to in writing, software
 * distributed under the License is distributed on an "AS IS" BASIS,
 * WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
 * See the License for the specific language governing permissions and
 * limitations under the License.
 *
 * Modified by the KubeiQ Authors: merged Headlamp's resourceMap/graph/graphModel.tsx,
 * graphLookup.ts and graphGrouping.tsx. Nodes carry KubeiQ map data (kind, status, reason)
 * instead of KubeObjects; plugin hooks and performance metrics were removed; a problems-only and
 * search filter works on whole connected components, and the overview sorts groups health first.
 * Grouping by node draws pods on the node each one runs on (Headlamp puts a whole component on
 * the node of its first pod), and groups by app label are kept apart per namespace. Instead of
 * dropping the least important nodes (Headlamp's graphSimplification.ts), a large map folds into
 * groups and draws a limited number of cards per level, the ones with problems first. A folded
 * card knows the pods behind it.
 */

import type { MapEdge, MapNode, MapStatus } from "@/lib/api";

export type GraphNode = {
  id: string;
  /** Set on leaf nodes: the resource this node shows. */
  resource?: MapNode;
  /** Set on groups that stand for something: a namespace, a node, an app label. */
  group?: { by: Exclude<GroupBy, "app">; label: string; namespace?: string };
  /** Child nodes left out of the drawing because there are too many (see `collapseGraph`). */
  omitted?: number;
  /** Group nodes contain child nodes and the edges between them. */
  nodes?: GraphNode[];
  edges?: GraphEdge[];
  collapsed?: boolean;
};

/** What the overview's groups are: connected apps, or those apps (or pods) gathered further. */
export type GroupBy = "app" | "namespace" | "node" | "instance";

export type GraphEdge = {
  id: string;
  source: string;
  target: string;
  /** Endpoint that may be shared without merging groups (a ReadWriteMany PVC). */
  shared?: "source" | "target" | null;
};

/** Higher weight = more important: picks a group's main node and its layout layer. */
const WEIGHTS: Record<string, number> = {
  HorizontalPodAutoscaler: 1000,
  Deployment: 980,
  StatefulSet: 960,
  DaemonSet: 960,
  CronJob: 960,
  ReplicaSet: 960,
  Job: 920,
  Pod: 800,
  Service: 790,
  HTTPRoute: 785,
  GRPCRoute: 785,
  PersistentVolumeClaim: 790,
  ConfigMap: 790,
  Secret: 790,
  Ingress: 780,
  Gateway: 770,
  NetworkPolicy: 760,
};

export function nodeWeight(node: GraphNode): number {
  return WEIGHTS[node.resource?.kind ?? ""] ?? 500;
}

export function forEachNode(graph: GraphNode, cb: (node: GraphNode) => void) {
  cb(graph);
  graph.nodes?.forEach((n) => forEachNode(n, cb));
}

const RANK: Record<MapStatus, number> = { healthy: 0, warning: 1, error: 2 };

/** A leaf's status, or the worst status inside a group. */
export function statusOf(node: GraphNode): MapStatus {
  if (node.resource) return node.resource.status;
  let worst: MapStatus = "healthy";
  node.nodes?.forEach((child) => {
    const status = statusOf(child);
    if (RANK[status] > RANK[worst]) worst = status;
  });
  return worst;
}

export function leafCount(node: GraphNode): number {
  let count = 0;
  forEachNode(node, (n) => {
    if (n.resource) count++;
  });
  return count;
}

function makeGraphLookup(nodes: GraphNode[], edges: GraphEdge[]) {
  const nodeMap = new Map(nodes.map((n) => [n.id, n]));
  const outgoing = new Map<string, GraphEdge[]>();
  const incoming = new Map<string, GraphEdge[]>();
  const add = (index: Map<string, GraphEdge[]>, id: string, edge: GraphEdge) => {
    const known = index.get(id);
    if (known) known.push(edge);
    else index.set(id, [edge]);
  };
  edges.forEach((edge) => {
    add(outgoing, edge.source, edge);
    add(incoming, edge.target, edge);
  });
  return {
    getOutgoingEdges: (id: string) => outgoing.get(id),
    getIncomingEdges: (id: string) => incoming.get(id),
    getNode: (id: string) => nodeMap.get(id),
  };
}

type Lookup = ReturnType<typeof makeGraphLookup>;

/** Breadth-first search collecting every node and edge connected to `start`. */
function findConnectedComponent(
  lookup: Lookup,
  start: GraphNode,
  visitedNodes: Set<string>,
  visitedEdges: Set<string>,
  componentNodes: GraphNode[],
  componentEdges: GraphEdge[],
) {
  const queue = [start];
  let index = 0;
  visitedNodes.add(start.id);
  componentNodes.push(start);

  const visit = (edge: GraphEdge, otherId: string) => {
    if (!visitedEdges.has(edge.id)) {
      visitedEdges.add(edge.id);
      componentEdges.push(edge);
    }
    if (!visitedNodes.has(otherId)) {
      const other = lookup.getNode(otherId);
      if (other) {
        visitedNodes.add(otherId);
        componentNodes.push(other);
        queue.push(other);
      }
    }
  };

  while (index < queue.length) {
    const node = queue[index++];
    lookup.getOutgoingEdges(node.id)?.forEach((edge) => visit(edge, edge.target));
    lookup.getIncomingEdges(node.id)?.forEach((edge) => visit(edge, edge.source));
  }
}

function getConnectedComponentGroups(nodes: GraphNode[], lookup: Lookup): GraphNode[] {
  const components: GraphNode[] = [];
  const visitedNodes = new Set<string>();
  const visitedEdges = new Set<string>();
  nodes.forEach((node) => {
    if (visitedNodes.has(node.id)) return;
    const componentNodes: GraphNode[] = [];
    const componentEdges: GraphEdge[] = [];
    findConnectedComponent(lookup, node, visitedNodes, visitedEdges, componentNodes, componentEdges);
    const main = getMainNode(componentNodes);
    components.push({
      id: "group-" + (main?.id ?? "unknown"),
      nodes: componentNodes,
      edges: componentEdges,
    });
  });
  return components;
}

/**
 * Nodes that must not merge otherwise separate components: every edge touching them names them
 * as the shared side, and they touch more than one neighbour (Headlamp #4310).
 */
function findSharedNodeIds(nodes: GraphNode[], lookup: Lookup): Set<string> {
  const shared = new Set<string>();
  nodes.forEach((node) => {
    const incoming = lookup.getIncomingEdges(node.id) ?? [];
    const outgoing = lookup.getOutgoingEdges(node.id) ?? [];
    const all = [...incoming, ...outgoing];
    const isShareable = (edge: GraphEdge) =>
      (edge.target === node.id && edge.shared === "target") ||
      (edge.source === node.id && edge.shared === "source");
    if (all.length === 0 || !all.every(isShareable)) return;
    const neighbours = new Set([...outgoing.map((e) => e.target), ...incoming.map((e) => e.source)]);
    if (neighbours.size > 1) shared.add(node.id);
  });
  return shared;
}

/** Components computed without shared nodes, which are then cloned into each component they touch. */
function getComponentsWithSharedNodesCloned(
  nodes: GraphNode[],
  edges: GraphEdge[],
  sharedIds: Set<string>,
  lookup: Lookup,
): GraphNode[] {
  const baseNodes = nodes.filter((n) => !sharedIds.has(n.id));
  const baseEdges = edges.filter((e) => !sharedIds.has(e.source) && !sharedIds.has(e.target));
  const components = getConnectedComponentGroups(baseNodes, makeGraphLookup(baseNodes, baseEdges));

  const componentOf = new Map<string, GraphNode>();
  components.forEach((c) => c.nodes?.forEach((n) => componentOf.set(n.id, c)));

  sharedIds.forEach((sharedId) => {
    const shared = lookup.getNode(sharedId);
    if (!shared) return;
    const byComponent = new Map<GraphNode, GraphEdge[]>();
    [...(lookup.getOutgoingEdges(sharedId) ?? []), ...(lookup.getIncomingEdges(sharedId) ?? [])].forEach((edge) => {
      const component = componentOf.get(edge.source === sharedId ? edge.target : edge.source);
      if (!component) return;
      const known = byComponent.get(component);
      if (known) known.push(edge);
      else byComponent.set(component, [edge]);
    });

    if (byComponent.size === 1) {
      const [[component, componentEdges]] = byComponent;
      component.nodes = [...(component.nodes ?? []), shared];
      component.edges = [...(component.edges ?? []), ...componentEdges];
      return;
    }
    byComponent.forEach((componentEdges, component) => {
      const cloneId = `${sharedId}--${component.id}`;
      component.nodes = [...(component.nodes ?? []), { ...shared, id: cloneId }];
      component.edges = [
        ...(component.edges ?? []),
        ...componentEdges.map((edge) => ({
          ...edge,
          id: `${edge.id}--${cloneId}`,
          source: edge.source === sharedId ? cloneId : edge.source,
          target: edge.target === sharedId ? cloneId : edge.target,
        })),
      ];
    });
  });
  return components;
}

function getConnectedComponents(nodes: GraphNode[], edges: GraphEdge[]): GraphNode[] {
  const lookup = makeGraphLookup(nodes, edges);
  const sharedIds = findSharedNodeIds(nodes, lookup);
  const components =
    sharedIds.size > 0
      ? getComponentsWithSharedNodesCloned(nodes, edges, sharedIds, lookup)
      : getConnectedComponentGroups(nodes, lookup);
  return components.map((c) => (c.nodes?.length === 1 ? c.nodes[0] : c));
}

/** The highest-weight node of a group, e.g. the Deployment of an app. */
export function getMainNode(nodes: GraphNode[]): GraphNode | undefined {
  let main: GraphNode | undefined;
  nodes.forEach((node) => {
    if (!main || nodeWeight(node) > nodeWeight(main)) main = node;
  });
  return main;
}

export type MapFilter = { problemsOnly: boolean; query: string };

function componentMatches(component: GraphNode, { problemsOnly, query }: MapFilter): boolean {
  const q = query.trim().toLowerCase();
  let problem = !problemsOnly;
  let found = !q;
  forEachNode(component, (n) => {
    if (!n.resource) return;
    if (n.resource.status !== "healthy") problem = true;
    if (q && `${n.resource.kind} ${n.resource.name}`.toLowerCase().includes(q)) found = true;
  });
  return problem && found;
}

/** Gather nodes under what `keyOf` says, keeping the ones it has no answer for as they are. */
function gather(
  nodes: GraphNode[],
  keyOf: (node: GraphNode) => GraphNode["group"] | undefined,
  { keepSingles }: { keepSingles: boolean },
): GraphNode[] {
  const groups = new Map<string, GraphNode>();
  const loose: GraphNode[] = [];
  nodes.forEach((node) => {
    const group = keyOf(node);
    if (!group) {
      loose.push(node);
      return;
    }
    const id = [group.by, group.namespace, group.label].filter(Boolean).join(":");
    const known = groups.get(id);
    if (known) known.nodes!.push(node);
    else groups.set(id, { id, group, nodes: [node], edges: [] });
  });
  return [...groups.values()].map((g) => (!keepSingles && g.nodes!.length === 1 ? g.nodes![0] : g)).concat(loose);
}

const INSTANCE = "app.kubernetes.io/instance";
/** The group of pods no node has taken yet. */
export const UNSCHEDULED = "Not scheduled";

/** The first answer among a component's resources, its main one first. */
function firstOf<T>(component: GraphNode, read: (resource: MapNode) => T | undefined): T | undefined {
  const main = component.resource ?? getMainNode(component.nodes ?? [])?.resource;
  const own = main && read(main);
  if (own !== undefined) return own;
  for (const n of component.nodes ?? []) {
    const value = n.resource && read(n.resource);
    if (value !== undefined) return value;
  }
  return undefined;
}

function byNamespace(components: GraphNode[]): GraphNode[] {
  return gather(
    components,
    (c) => {
      const label = firstOf(c, (r) => r.namespace ?? undefined);
      return label ? { by: "namespace", label } : undefined;
    },
    { keepSingles: true },
  );
}

/** Helm and most charts name a release in this label. The same name in two namespaces is two releases. */
function byInstance(components: GraphNode[]): GraphNode[] {
  return gather(
    components,
    (c) => firstOf(c, (r) => (r.labels[INSTANCE] ? { by: "instance" as const, label: r.labels[INSTANCE], namespace: r.namespace ?? undefined } : undefined)),
    { keepSingles: false },
  );
}

/** Build the root graph: groups of what is connected, or gathered further, by importance. */
export function groupGraph(mapNodes: MapNode[], mapEdges: MapEdge[], filter: MapFilter, groupBy: GroupBy = "app"): GraphNode {
  let groups: GraphNode[];
  if (groupBy === "node") {
    // Only pods run on nodes, and one app's pods run on several, so the pods are what is drawn.
    const pods = mapNodes.filter((n) => n.kind === "Pod").map((resource) => ({ id: resource.id, resource }));
    groups = gather(
      pods.filter((p) => componentMatches(p, filter)),
      (p) => ({ by: "node", label: p.resource!.facts.Node ?? UNSCHEDULED }),
      { keepSingles: true },
    );
  } else {
    const nodes: GraphNode[] = mapNodes.map((resource) => ({ id: resource.id, resource }));
    const components = getConnectedComponents(nodes, mapEdges).filter((c) => componentMatches(c, filter));
    groups = groupBy === "namespace" ? byNamespace(components) : groupBy === "instance" ? byInstance(components) : components;
  }

  const root: GraphNode = { id: "root", nodes: groups, edges: [] };

  // Groups with connections first, then bigger groups, then by kind weight.
  const sortWeight = (n: GraphNode) => {
    let weight = nodeWeight(n.nodes ? (getMainNode(n.nodes) ?? n) : n);
    if (n.nodes && n.edges) {
      if (n.edges.length > 0) weight += 10000;
      weight += n.nodes.length * 10;
    }
    return weight;
  };
  forEachNode(root, (node) => {
    if (!node.nodes || node.nodes.length < 2) return;
    const weight = new Map(node.nodes.map((n) => [n, sortWeight(n)]));
    node.nodes.sort((a, b) => weight.get(b)! - weight.get(a)!);
    // Problems first wherever cards stand side by side: failing, then degraded, then healthy
    // (stable within). Inside an app the layout follows its connections instead.
    if (node.edges && node.edges.length > 0) return;
    const rank = new Map(node.nodes.map((n) => [n, RANK[statusOf(n)]]));
    node.nodes.sort((a, b) => rank.get(b)! - rank.get(a)!);
  });
  return root;
}

const isIt = (node: GraphNode, id: string) => node.id === id || (!node.nodes && node.resource?.id === id);

/**
 * The groups that lead to `id`, outermost first, without the root: [namespace, app]. The last one
 * is the group itself when `id` is a group. An object shared by several apps (a network policy)
 * is found in the first one.
 */
export function pathTo(graph: GraphNode, id: string): GraphNode[] {
  for (const child of graph.nodes ?? []) {
    if (!child.nodes) {
      if (isIt(child, id)) return graph.id === "root" ? [] : [graph];
      continue;
    }
    if (child.id === id) return graph.id === "root" ? [child] : [graph, child];
    const found = pathTo(child, id);
    if (found.length > 0) return graph.id === "root" ? found : [graph, ...found];
  }
  return [];
}

/** The resource a drawn node shows, also when it is one of the copies of a shared object. */
export function resourceAt(graph: GraphNode, id: string): MapNode | undefined {
  let found: MapNode | undefined;
  forEachNode(graph, (n) => {
    if (!found && n.id === id) found = n.resource;
  });
  return found;
}

/** The most cards one level of the map draws. More than this is neither readable nor fast. */
export const MAX_CARDS = 300;
/** "Expand All" draws every object, so it is offered up to this many. */
export const MAX_EXPANDED = 600;
/** Labelled groups open side by side while they hold this many cards together. */
const MAX_OPEN = 80;

/** The first `max` children, problems first, always with the one that is selected. */
function limited(group: GraphNode, selectedId: string | null, max: number): GraphNode {
  const nodes = group.nodes ?? [];
  if (nodes.length <= max) return group;
  const kept = new Set([...nodes].sort((a, b) => RANK[statusOf(b)] - RANK[statusOf(a)]).slice(0, max));
  const selected = selectedId ? nodes.find((n) => isIt(n, selectedId)) : undefined;
  if (selected) kept.add(selected);
  return { ...group, nodes: nodes.filter((n) => kept.has(n)), omitted: nodes.length - kept.size };
}

/**
 * Collapse groups to a stacked preview, except the selected one. When a group is selected, only
 * that group is shown (Headlamp's focus behaviour). Every level draws at most `MAX_CARDS`, so a
 * cluster of thousands of objects stays as quick as a small one.
 */
export function collapseGraph(
  graph: GraphNode,
  { selectedId, expandAll }: { selectedId: string | null; expandAll: boolean },
): GraphNode {
  const selectedGroup = selectedId ? pathTo(graph, selectedId).at(-1) : undefined;
  const root: GraphNode = selectedGroup ? { ...graph, nodes: [selectedGroup] } : graph;

  const labelled = (root.nodes ?? []).filter((n) => n.group && n.nodes);
  const openLabelled = labelled.reduce((sum, n) => sum + n.nodes!.length, 0) <= MAX_OPEN;
  const expand = expandAll && canExpand(root);

  const collapse = (group: GraphNode): GraphNode => {
    if (!group.nodes) return group;
    const open =
      group.id === "root" ||
      expand ||
      group === selectedGroup ||
      (group.group ? openLabelled : group.nodes.length <= 10 && (group.edges?.length ?? 0) === 0);
    // A collapsed group is one card: what is inside is only counted, never drawn.
    if (!open) return { ...group, collapsed: true };
    const shown = expand ? group : limited(group, selectedId, MAX_CARDS);
    return { ...shown, nodes: shown.nodes!.map(collapse), collapsed: false };
  };
  return collapse(root);
}

/** Whether every object of this graph can be drawn at once. */
export function canExpand(graph: GraphNode): boolean {
  return leafCount(graph) <= MAX_EXPANDED;
}

/** Objects or groups the drawing leaves out, and how many it could have shown at those levels. */
export function omittedFrom(graph: GraphNode): { omitted: number; of: number } {
  const total = { omitted: 0, of: 0 };
  forEachNode(graph, (n) => {
    if (n.collapsed || !n.omitted) return;
    total.omitted += n.omitted;
    total.of += n.omitted + (n.nodes?.length ?? 0);
  });
  return total;
}

export type CardCounts = { objects: number; problems: number };

/** What a group card says: how many objects it holds and how many of them have a problem. */
export function countsOf(node: GraphNode): CardCounts {
  // A shared object has a copy in every app it touches; it counts once.
  const seen = new Map<string, boolean>();
  forEachNode(node, (n) => {
    if (n.resource) seen.set(n.resource.id, n.resource.status !== "healthy");
  });
  return { objects: seen.size, problems: [...seen.values()].filter(Boolean).length };
}

/** Dots a card has room for; the pods beyond them are a number. */
export const MAX_POD_DOTS = 9;

export type PodStrip = { counts: Record<MapStatus, number>; total: number; dots: MapStatus[]; more: number };

/** The pods behind a card as a row of dots, the ones with problems first; null without pods. */
export function podsOf(node: GraphNode): PodStrip | null {
  const counts: PodStrip["counts"] = { error: 0, warning: 0, healthy: 0 };
  const seen = new Set<string>();
  forEachNode(node, ({ resource }) => {
    if (resource?.kind !== "Pod" || seen.has(resource.id)) return;
    seen.add(resource.id);
    counts[resource.status]++;
  });
  const total = seen.size;
  if (total === 0) return null;
  const dots: MapStatus[] = [];
  for (const status of ["error", "warning", "healthy"] as const) {
    const room = Math.min(counts[status], MAX_POD_DOTS - dots.length);
    for (let i = 0; i < room; i++) dots.push(status);
  }
  return { counts, total, dots, more: total - dots.length };
}

/** The strip in words, in the map's own terms: "6 pods: 1 broken, 5 healthy". */
export function podsLabel({ counts, total }: PodStrip): string {
  const parts = [
    counts.error && `${counts.error} broken`,
    counts.warning && `${counts.warning} ${counts.warning === 1 ? "needs" : "need"} attention`,
    counts.healthy && `${counts.healthy} healthy`,
  ].filter(Boolean);
  return `${total} ${total === 1 ? "pod" : "pods"}: ${parts.join(", ")}`;
}

/** Changes when what is drawn changes: a card, its status, its counts or its pods. */
export function drawingKey(graph: GraphNode): string {
  const parts: string[] = [];
  const visit = (n: GraphNode) => {
    const { objects, problems } = n.collapsed ? countsOf(n) : { objects: 1, problems: 0 };
    const pods = n.collapsed ? podsOf(n)?.counts : undefined;
    parts.push(
      `${n.id}:${statusOf(n)}:${objects}:${problems}:${n.nodes && !n.collapsed ? (n.edges?.length ?? 0) : ""}:${pods ? `${pods.error}.${pods.warning}.${pods.healthy}` : ""}`,
    );
    if (!n.collapsed) n.nodes?.forEach(visit);
  };
  visit(graph);
  return parts.join("|");
}
