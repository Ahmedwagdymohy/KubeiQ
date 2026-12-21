"use client";

import { useQueries, useQuery } from "@tanstack/react-query";

import { HEALTH_REFRESH_MS, healthKey } from "@/hooks/use-cluster-health";
import { api, type Cluster } from "@/lib/api";
import { clusterTone } from "@/lib/clusters";
import { byNamespace, byUrgency, countsOf, type Counts, type NamespaceHealth, type Workload } from "@/lib/fleet";

export type ClusterHealth = {
  cluster: Cluster;
  /** Workloads that are failing or degraded, the failing ones first. */
  workloads: Workload[];
  /** Namespaces that hold a problem. */
  namespaces: NamespaceHealth[];
  counts: Counts;
  /** Every workload KubeiQ checked, healthy ones included. */
  total: number;
  /** "ready" means the workloads were actually checked. */
  state: "loading" | "ready" | "offline" | "no-access" | "error";
  error: string | null;
  updatedAt: number;
};

const NONE: Counts = { healthy: 0, degraded: 0, failing: 0 };

/**
 * Workload health for every cluster: one small call per cluster (the server merges the
 * namespaces a member may see), under the same key the status bar reads, so both show one answer.
 */
export function useFleet() {
  const clusters = useQuery({ queryKey: ["clusters"], queryFn: api.clusters });
  const list = clusters.data ?? [];

  const checks = useQueries({
    queries: list.map((cluster) => ({
      queryKey: healthKey(cluster.id),
      queryFn: () => api.workloadHealth(cluster.id),
      enabled: Boolean(cluster.status?.reachable),
      refetchInterval: HEALTH_REFRESH_MS,
    })),
  });

  const health: ClusterHealth[] = list.map((cluster, i) => {
    const q = checks[i];
    const tone = clusterTone(cluster);
    const unreachable = !cluster.status?.reachable;
    const state: ClusterHealth["state"] = unreachable
      ? tone === "no-access"
        ? "no-access"
        : tone === "checking"
          ? "loading"
          : "offline"
      : q?.data
        ? "ready"
        : q?.error
          ? tone === "no-access"
            ? "no-access"
            : "error"
          : "loading";
    return {
      cluster,
      workloads: q?.data ? byUrgency(q.data.unhealthy) : [],
      namespaces: q?.data ? byNamespace(byUrgency(q.data.unhealthy)) : [],
      counts: q?.data ? countsOf(q.data) : NONE,
      total: q?.data?.total ?? 0,
      state,
      error:
        state === "offline"
          ? (cluster.status?.error ?? "Cluster unreachable")
          : state === "no-access"
            ? (cluster.status?.error ?? "KubeiQ cannot read this cluster")
            : state === "error"
              ? (q.error as Error).message
              : null,
      updatedAt: q?.dataUpdatedAt ?? 0,
    };
  });

  const refetch = () => {
    clusters.refetch();
    checks.forEach((c, i) => {
      if (list[i]?.status?.reachable) c.refetch();
    });
  };

  return {
    clusters,
    health,
    loading: clusters.isPending || health.some((h) => h.state === "loading"),
    fetching: clusters.isFetching || checks.some((c) => c.isFetching),
    refetch,
  };
}
