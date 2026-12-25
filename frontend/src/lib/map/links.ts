import type { MapNode } from "@/lib/api";
import { managerHref } from "@/lib/fleet";
import type { GroupBy } from "@/lib/map/graph";

/** Kinds on the map that are not workloads, and the list Cluster Manager shows them in. */
const MANAGER_KIND: Record<string, string> = {
  ReplicaSet: "apps/v1/replicasets",
  Service: "core/v1/services",
  Ingress: "networking.k8s.io/v1/ingresses",
  ConfigMap: "core/v1/configmaps",
  Secret: "core/v1/secrets",
  PersistentVolumeClaim: "core/v1/persistentvolumeclaims",
  HorizontalPodAutoscaler: "autoscaling/v2/horizontalpodautoscalers",
  NetworkPolicy: "networking.k8s.io/v1/networkpolicies",
  Gateway: "gateway.networking.k8s.io/v1/gateways",
  HTTPRoute: "gateway.networking.k8s.io/v1/httproutes",
  GRPCRoute: "gateway.networking.k8s.io/v1/grpcroutes",
};

const WORKLOADS = new Set(["Deployment", "StatefulSet", "DaemonSet", "Job", "CronJob", "Pod"]);

/** Kinds whose Cluster Manager panel has a Logs tab (their own logs, or their pods'). */
const HAS_LOGS = new Set(["Pod", "Deployment", "StatefulSet", "DaemonSet", "ReplicaSet", "Job", "Service"]);

/** Cluster Manager link that opens this object, on a tab when one is given. Null for kinds it cannot open. */
export function managerLink(cluster: string, node: MapNode, tab?: "logs"): string | null {
  if (!node.namespace) return null;
  let href: string;
  if (WORKLOADS.has(node.kind)) {
    href = managerHref(cluster, { ref: node.id, kind: node.kind, namespace: node.namespace, name: node.name, status: node.status, reason: node.reason });
  } else if (MANAGER_KIND[node.kind]) {
    const q = new URLSearchParams({ cluster, namespace: node.namespace, name: node.name, in: node.namespace, kind: MANAGER_KIND[node.kind] });
    href = `/manager?${q.toString()}`;
  } else return null;
  return tab ? `${href}&tab=${tab}` : href;
}

/** The same link on the Logs tab, for pods and for the kinds that have pods. */
export function logsLink(cluster: string, node: MapNode): string | null {
  return HAS_LOGS.has(node.kind) ? managerLink(cluster, node, "logs") : null;
}

export type MapView = {
  cluster: string | null;
  namespace: string;
  /** The selected object's ref ("Deployment/shop/checkout"), as in a link from Cluster Manager. */
  select: string | null;
  q: string;
  problems: boolean;
  expand: boolean;
  /** Null: not chosen, so the map picks what suits its size. */
  group: GroupBy | null;
  /** The Network layer is on. */
  network?: boolean;
};

/** The Map's address for a view, so what is on screen can be shared. */
export function mapUrl(view: MapView): string {
  const q = new URLSearchParams();
  if (view.cluster) q.set("cluster", view.cluster);
  if (view.namespace) q.set("namespace", view.namespace);
  if (view.select) q.set("select", view.select);
  if (view.q.trim()) q.set("q", view.q.trim());
  if (view.problems) q.set("problems", "1");
  if (view.expand) q.set("expand", "1");
  if (view.group) q.set("group", view.group);
  if (view.network) q.set("layer", "network");
  const text = q.toString();
  return text ? `/map?${text}` : "/map";
}
