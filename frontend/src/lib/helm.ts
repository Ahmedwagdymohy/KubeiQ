import type { HelmRelease, HelmObject, WorkloadHealth } from "@/lib/api";
import { HELM_RELEASES } from "@/lib/navigation";

/** Helm's own words for the state of a release, as a sentence would say them. */
const STATUS: Record<string, { label: string; tone: "ok" | "warning" | "bad" | "done" }> = {
  deployed: { label: "Deployed", tone: "ok" },
  failed: { label: "Failed", tone: "bad" },
  "pending-install": { label: "Installing", tone: "warning" },
  "pending-upgrade": { label: "Upgrading", tone: "warning" },
  "pending-rollback": { label: "Rolling back", tone: "warning" },
  uninstalling: { label: "Uninstalling", tone: "warning" },
  superseded: { label: "Replaced", tone: "done" },
  uninstalled: { label: "Uninstalled", tone: "done" },
};

export function helmStatus(status: string | null) {
  return STATUS[status ?? ""] ?? { label: "Unknown", tone: "done" as const };
}

/** The status of a release: a change that was cut off is "Stuck", not still going on. */
export function releaseStatus(release: Pick<HelmRelease, "status" | "advice">) {
  const cutOff = release.advice?.tone === "critical" && release.status !== "failed";
  return cutOff ? { label: "Stuck", tone: "bad" as const } : helmStatus(release.status);
}

export function chartText(release: Pick<HelmRelease, "charts">): string {
  return release.charts.map((c) => [c.name, c.version].filter(Boolean).join(" ")).join(", ");
}

const WORKLOADS = new Set(["Deployment", "StatefulSet", "DaemonSet", "Job", "CronJob"]);

export type ObjectHealth = { state: "failing" | "degraded" | "healthy" | "unknown"; reason?: string };

/**
 * How an object of a release is doing, from the health every screen shares. Null for kinds that
 * are neither healthy nor unhealthy by themselves, such as a ConfigMap nothing complains about.
 */
export function objectHealth(object: HelmObject, health: WorkloadHealth | undefined): ObjectHealth | null {
  const ref = `${object.kind}/${object.namespace ?? ""}/${object.name}`;
  const problem = health?.unhealthy.find((w) => w.ref === ref) ?? health?.unhealthy.find((w) => w.broken === ref);
  if (problem) return { state: problem.status, reason: problem.reason };
  if (!WORKLOADS.has(object.kind)) return null;
  // Something could not be read, so "healthy" would be a guess.
  return { state: !health || health.gaps.length > 0 ? "unknown" : "healthy" };
}

export function releaseHref(cluster: string, namespace: string, name: string): string {
  return `/manager?${new URLSearchParams({ cluster, namespace, kind: HELM_RELEASES, name, in: namespace })}`;
}

export function objectHref(cluster: string, o: HelmObject): string {
  const q = new URLSearchParams({ cluster, namespace: o.namespace ?? "", kind: `${o.group || "core"}/${o.version}/${o.resource}`, name: o.name });
  if (o.namespace) q.set("in", o.namespace);
  return `/manager?${q}`;
}
