import type { UnhealthyWorkload, WorkloadHealth } from "@/lib/api";

/** A workload that needs attention, as the fleet-health endpoint reports it. */
export type Workload = UnhealthyWorkload;
export type WorkloadStatus = "healthy" | "degraded" | "failing";
export type Counts = Record<WorkloadStatus, number>;

/** Anything that names an object: a workload, or the object that is actually broken. */
export type ObjectRef = { kind: string; namespace: string; name: string };

const RANK: Record<Workload["status"], number> = { degraded: 1, failing: 2 };

/** Failing first, then degraded, each by name. */
export function byUrgency(workloads: Workload[]): Workload[] {
  return [...workloads].sort((a, b) => RANK[b.status] - RANK[a.status] || a.name.localeCompare(b.name));
}

export function countsOf(health: Pick<WorkloadHealth, "healthy" | "degraded" | "failing">): Counts {
  return { healthy: health.healthy, degraded: health.degraded, failing: health.failing };
}

export type NamespaceHealth = { namespace: string; workloads: Workload[]; failing: number; degraded: number };

/** The namespaces that hold a problem, the ones with failing workloads first. */
export function byNamespace(workloads: Workload[]): NamespaceHealth[] {
  const groups = new Map<string, Workload[]>();
  for (const w of workloads) groups.set(w.namespace, [...(groups.get(w.namespace) ?? []), w]);
  return [...groups.entries()]
    .map(([namespace, items]) => ({
      namespace,
      workloads: items,
      failing: items.filter((w) => w.status === "failing").length,
      degraded: items.filter((w) => w.status === "degraded").length,
    }))
    .sort((a, b) => b.failing - a.failing || b.degraded - a.degraded || a.namespace.localeCompare(b.namespace));
}

/**
 * What is actually broken: the workload itself, or the object named in `broken`
 * ("Service/shop/checkout") when the workload runs and something around it does not.
 */
export function brokenObject(w: Workload): ObjectRef {
  const [kind, namespace, ...name] = (w.broken ?? "").split("/");
  if (kind && namespace && name.length) return { kind, namespace, name: name.join("/") };
  return { kind: w.kind, namespace: w.namespace, name: w.name };
}

const MANAGER_KIND: Record<string, string> = {
  Deployment: "apps/v1/deployments",
  StatefulSet: "apps/v1/statefulsets",
  DaemonSet: "apps/v1/daemonsets",
  ReplicaSet: "apps/v1/replicasets",
  Job: "batch/v1/jobs",
  CronJob: "batch/v1/cronjobs",
  Pod: "core/v1/pods",
  Service: "core/v1/services",
  ConfigMap: "core/v1/configmaps",
  Secret: "core/v1/secrets",
  PersistentVolumeClaim: "core/v1/persistentvolumeclaims",
  Ingress: "networking.k8s.io/v1/ingresses",
  NetworkPolicy: "networking.k8s.io/v1/networkpolicies",
  HorizontalPodAutoscaler: "autoscaling/v2/horizontalpodautoscalers",
  Gateway: "gateway.networking.k8s.io/v1/gateways",
  HTTPRoute: "gateway.networking.k8s.io/v1/httproutes",
  GRPCRoute: "gateway.networking.k8s.io/v1/grpcroutes",
};

/**
 * Cluster Manager link that opens this object's panel. Only kind, namespace and name are read;
 * callers may pass a whole workload or map node (other fields are ignored).
 */
export function managerHref(cluster: string, w: ObjectRef & { [other: string]: unknown }): string {
  const q = new URLSearchParams({ cluster, namespace: w.namespace, name: w.name, in: w.namespace });
  if (MANAGER_KIND[w.kind] && w.kind !== "Pod") q.set("kind", MANAGER_KIND[w.kind]);
  return `/manager?${q.toString()}`;
}

/** Cluster Doctor link that scans the namespace and opens this workload's incident. */
export function investigateHref(cluster: string, w: { namespace: string; ref: string }): string {
  const q = new URLSearchParams({ cluster, namespace: w.namespace, focus: w.ref });
  return `/doctor?${q.toString()}`;
}
