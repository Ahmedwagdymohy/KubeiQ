/** Links from a resource ref ("Deployment/shop/checkout", "Node/worker-1") to Cluster Manager and the Map. */

const MANAGER_KIND: Record<string, string> = {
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
  ConfigMap: "core/v1/configmaps",
  HorizontalPodAutoscaler: "autoscaling/v2/horizontalpodautoscalers",
  Ingress: "networking.k8s.io/v1/ingresses",
};

const NAME = "[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?";

/** A whole string that is a ref to a kind Cluster Manager can open. */
const REF = new RegExp(`^(${Object.keys(MANAGER_KIND).join("|")})/(?:(${NAME})/)?(${NAME})$`);

/** The same refs inside running text; split with it and the odd parts are refs. */
export const REF_IN_TEXT = new RegExp(`\\b((?:${Object.keys(MANAGER_KIND).join("|")})/${NAME}(?:/${NAME})?)`, "g");

export type ResourceRef = { kind: string; namespace: string | null; name: string };

/** "Kind/namespace/name", or "Kind/name" for cluster-wide objects such as nodes. */
export function parseRef(ref: string): ResourceRef {
  const parts = ref.split("/");
  return parts.length === 3
    ? { kind: parts[0], namespace: parts[1], name: parts[2] }
    : { kind: parts[0], namespace: null, name: parts.at(-1) ?? ref };
}

export function isRef(text: string): boolean {
  return REF.test(text);
}

/** Cluster Manager link that opens this object, or null for a kind it has no list for. */
export function managerHref(cluster: string, ref: string): string | null {
  const { kind, namespace, name } = parseRef(ref);
  const key = MANAGER_KIND[kind];
  if (!key || !name) return null;
  const q = new URLSearchParams({ cluster, kind: key, name });
  if (namespace) {
    q.set("namespace", namespace);
    q.set("in", namespace);
  }
  return `/manager?${q.toString()}`;
}

/** Cluster Map link that opens the object's namespace with the object selected. */
export function mapHref(cluster: string, ref: string): string {
  const { namespace } = parseRef(ref);
  const q = new URLSearchParams({ cluster });
  if (namespace) q.set("namespace", namespace);
  q.set("select", ref);
  return `/map?${q.toString()}`;
}
