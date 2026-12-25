import { expect, test } from "@playwright/test";

import type { MapEdge, MapNode } from "@/lib/api";
import {
  canExpand,
  collapseGraph,
  countsOf,
  drawingKey,
  forEachNode,
  groupGraph,
  MAX_CARDS,
  MAX_POD_DOTS,
  omittedFrom,
  pathTo,
  podsLabel,
  podsOf,
  resourceAt,
  UNSCHEDULED,
  type GraphNode,
  type GroupBy,
} from "@/lib/map/graph";
import { layoutGraph } from "@/lib/map/layout";

/**
 * How the Cluster Map groups and simplifies, on made-up graphs. Needs no browser and no running
 * KubeiQ: `pnpm exec playwright test e2e/map-graph.spec.ts`.
 */
const EVERYTHING = { problemsOnly: false, query: "" };

function node(kind: string, namespace: string, name: string, more: Partial<MapNode> = {}): MapNode {
  const id = `${kind}/${namespace}/${name}`;
  return { id, kind, name, namespace, status: "healthy", reason: null, investigate: null, facts: {}, labels: {}, ...more };
}

const edge = (source: MapNode, target: MapNode, shared: MapEdge["shared"] = null): MapEdge => ({
  id: `${source.id}->${target.id}`,
  source: source.id,
  target: target.id,
  shared,
});

/** Apps of 10 objects over some namespaces, one policy per namespace over all its pods; one pod in 100 fails. */
function cluster(objects: number, namespaces: number) {
  const nodes: MapNode[] = [];
  const edges: MapEdge[] = [];
  const policies = Array.from({ length: namespaces }, (_, i) => node("NetworkPolicy", `team-${i}`, "default-deny"));
  nodes.push(...policies);
  for (let i = 0; i < (objects - namespaces) / 10; i++) {
    const ns = `team-${i % namespaces}`;
    const app = `app-${i}`;
    const labels = { "app.kubernetes.io/instance": `release-${Math.floor(i / namespaces / 2)}` };
    const deployment = node("Deployment", ns, app, { labels });
    const set = node("ReplicaSet", ns, `${app}-7f9c`, { labels });
    const service = node("Service", ns, app);
    const ingress = node("Ingress", ns, app);
    const config = node("ConfigMap", ns, `${app}-config`);
    const secret = node("Secret", ns, `${app}-db`);
    nodes.push(deployment, set, service, ingress, config, secret);
    edges.push(edge(set, deployment), edge(ingress, service));
    for (let p = 0; p < 4; p++) {
      const pod = node("Pod", ns, `${app}-7f9c-${p}`, {
        labels,
        facts: { Node: `node-${(i + p) % 40}` },
        status: (i * 4 + p) % 100 === 0 ? "error" : "healthy",
      });
      nodes.push(pod);
      edges.push(edge(pod, set), edge(service, pod), edge(pod, config), edge(pod, secret));
      edges.push(edge(policies[i % namespaces], pod, "source"));
    }
  }
  return { nodes, edges };
}

const names = (graph: GraphNode) => (graph.nodes ?? []).map((n) => n.group?.label ?? n.id);

function drawn(graph: GraphNode): number {
  let count = 0;
  const visit = (n: GraphNode) => {
    count++;
    if (!n.collapsed) n.nodes?.forEach(visit);
  };
  graph.nodes?.forEach(visit);
  return count;
}

test("a policy over a whole namespace does not join its apps, and opens from any of them", () => {
  const { nodes, edges } = cluster(21, 1);
  const graph = groupGraph(nodes, edges, EVERYTHING);
  expect(graph.nodes).toHaveLength(2);
  const copies = graph.nodes!.map((app) => app.nodes!.find((n) => n.resource?.kind === "NetworkPolicy")!.id);
  expect(new Set(copies).size).toBe(2);
  expect(resourceAt(graph, copies[1])?.name).toBe("default-deny");
  expect(pathTo(graph, copies[1])).toEqual([graph.nodes![1]]);
  // A link to the policy itself finds it in an app that has it.
  expect(pathTo(graph, "NetworkPolicy/team-0/default-deny")).toHaveLength(1);
  expect(countsOf(graph).objects).toBe(nodes.length);
});

test("grouping by node draws each pod on its node and keeps the ones no node took", () => {
  const nodes = [
    node("Deployment", "shop", "web"),
    node("Pod", "shop", "web-1", { facts: { Node: "n1" } }),
    node("Pod", "shop", "web-2", { facts: { Node: "n2" }, status: "error" }),
    node("Pod", "shop", "web-3", { status: "warning" }),
  ];
  const graph = groupGraph(nodes, nodes.slice(1).map((p) => edge(p, nodes[0])), EVERYTHING, "node");
  // Problems first: the failing node, then the waiting pod, then the healthy node.
  expect(names(graph)).toEqual(["n2", UNSCHEDULED, "n1"]);
  const problems = groupGraph(nodes, [], { problemsOnly: true, query: "" }, "node");
  expect(names(problems)).toEqual(["n2", UNSCHEDULED]);
});

test("grouping by app label gathers a release's apps, apart per namespace", () => {
  const labels = { "app.kubernetes.io/instance": "shop" };
  const nodes = [
    node("Deployment", "prod", "web", { labels }),
    node("StatefulSet", "prod", "db", { labels }),
    node("Deployment", "test", "web", { labels }),
    node("StatefulSet", "test", "db", { labels }),
    node("Deployment", "prod", "other"),
    node("Deployment", "prod", "alone", { labels: { "app.kubernetes.io/instance": "alone" } }),
  ];
  const graph = groupGraph(nodes, [], EVERYTHING, "instance");
  const groups = graph.nodes!.filter((n) => n.group);
  expect(groups.map((g) => `${g.group!.namespace}/${g.group!.label}`).sort()).toEqual(["prod/shop", "test/shop"]);
  // No label, or alone in its release: no frame around a single card.
  expect(graph.nodes!.filter((n) => !n.group).map((n) => n.id).sort()).toEqual(["Deployment/prod/alone", "Deployment/prod/other"]);
});

test("a selected app is shown alone, with the way back through its namespace", () => {
  const { nodes, edges } = cluster(5000, 50);
  const graph = groupGraph(nodes, edges, EVERYTHING, "namespace");
  const path = pathTo(graph, "Deployment/team-7/app-7");
  expect(path.map((g) => g.group?.label ?? "app")).toEqual(["team-7", "app"]);
  const focused = collapseGraph(graph, { selectedId: "Deployment/team-7/app-7", expandAll: false });
  expect(focused.nodes).toHaveLength(1);
  expect(focused.nodes![0].collapsed).toBe(false);
  expect(countsOf(focused).objects).toBe(11); // the app and the policy over it
});

test("a level with too many cards draws the ones with problems and says what it left out", () => {
  const { nodes, edges } = cluster(5000, 50);
  const graph = groupGraph(nodes, edges, EVERYTHING);
  const total = graph.nodes!.length;
  const shown = collapseGraph(graph, { selectedId: null, expandAll: true }); // refused: too many
  expect(canExpand(graph)).toBe(false);
  expect(drawn(shown)).toBe(MAX_CARDS);
  expect(omittedFrom(shown)).toEqual({ omitted: total - MAX_CARDS, of: total });
  expect(countsOf(shown).problems).toBe(countsOf(graph).problems);
});

/** One app: a Deployment and pods with these statuses. */
function app(...statuses: MapNode["status"][]) {
  const nodes = [node("Deployment", "shop", "web"), ...statuses.map((status, i) => node("Pod", "shop", `web-${i}`, { status }))];
  return groupGraph(nodes, nodes.slice(1).map((p) => edge(p, nodes[0])), EVERYTHING);
}

test("an app's pods are dots, the ones with problems first, and also words", () => {
  const strip = podsOf(app("healthy", "warning", "healthy", "error"))!;
  expect(strip.dots).toEqual(["error", "warning", "healthy", "healthy"]);
  expect(strip.more).toBe(0);
  expect(podsLabel(strip)).toBe("4 pods: 1 broken, 1 needs attention, 2 healthy");
  expect(podsLabel(podsOf(app("healthy"))!)).toBe("1 pod: 1 healthy");
  // Only pods count, and no pods is no strip.
  expect(podsOf({ id: "x", resource: node("Deployment", "shop", "web") })).toBeNull();
});

test("a card with many pods shows as many dots as fit and the rest as a number", () => {
  const statuses = Array.from({ length: 5000 }, (_, i) => (i > 4996 ? "error" : "healthy") as MapNode["status"]);
  const strip = podsOf(app(...statuses))!;
  expect(strip.dots).toHaveLength(MAX_POD_DOTS);
  expect(strip.dots.slice(0, 4)).toEqual(["error", "error", "error", "healthy"]);
  expect(strip.more).toBe(5000 - MAX_POD_DOTS);
  expect(podsLabel(strip)).toBe("5000 pods: 3 broken, 4997 healthy");
});

test("the map is drawn again when only the pods of a folded card change", () => {
  const key = (...statuses: MapNode["status"][]) =>
    drawingKey(collapseGraph(app(...statuses), { selectedId: null, expandAll: false }));
  // Same worst status and the same number of problems; other dots.
  expect(key("error", "error", "warning")).not.toBe(key("error", "warning", "warning"));
  expect(key("error", "warning")).toBe(key("warning", "error"));
});

test("only folded cards get a strip", async () => {
  const folded = await layoutGraph(collapseGraph(app("healthy", "error"), { selectedId: null, expandAll: false }), 1.6);
  expect(folded.nodes.map((n) => n.data.pods?.total)).toEqual([2]);
  const open = await layoutGraph(collapseGraph(app("healthy", "error"), { selectedId: null, expandAll: true }), 1.6);
  expect(open.nodes.every((n) => n.data.pods === null)).toBe(true);
});

const LIMIT_MS = 5000; // well above what it takes on a laptop (printed), below what people put up with
for (const [name, namespaces, groupBy, select] of [
  ["all namespaces, as it opens", 50, "namespace", null],
  ["all namespaces, one namespace opened", 50, "namespace", "namespace:team-3"],
  ["all namespaces by app", 50, "app", null],
  ["all namespaces by node", 50, "node", null],
  ["all namespaces by app label", 50, "instance", null],
  ["one namespace holding everything", 1, "app", null],
] as [string, number, GroupBy, string | null][]) {
  test(`5,000 objects: ${name}`, async () => {
    const { nodes, edges } = cluster(5000, namespaces);
    await layoutGraph(groupGraph(nodes.slice(0, 20), [], EVERYTHING), 1.6); // the layout engine starts up once
    const started = performance.now();
    const graph = groupGraph(nodes, edges, EVERYTHING, groupBy);
    const grouped = performance.now();
    const view = collapseGraph(graph, { selectedId: select, expandAll: false });
    const flow = await layoutGraph(view, 1.6);
    const done = performance.now();
    console.log(
      `${name}: ${nodes.length} objects, ${edges.length} relations -> ${flow.nodes.length} cards; ` +
        `group ${Math.round(grouped - started)} ms, layout ${Math.round(done - grouped)} ms`,
    );
    expect(flow.nodes.length).toBeGreaterThan(0);
    expect(flow.nodes.length).toBeLessThanOrEqual(MAX_CARDS + 1);
    // Every object is still on the map: inside a card, or in what the notice counts.
    const objects = new Set<string>();
    forEachNode(graph, (n) => n.resource && objects.add(n.resource.id));
    expect(objects.size).toBe(groupBy === "node" ? nodes.filter((n) => n.kind === "Pod").length : nodes.length);
    expect(done - started).toBeLessThan(LIMIT_MS);
  });
}
