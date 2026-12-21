"use client";

import { useQuery } from "@tanstack/react-query";

import { api } from "@/lib/api";

export const HEALTH_REFRESH_MS = 30_000;

/** One query key per cluster and namespace, so every screen shares the same answer. */
export const healthKey = (cluster: string, namespace?: string | null) => ["health", cluster, namespace ?? null] as const;

/**
 * Workload health of a cluster (failing, degraded, healthy), from the same detectors as Cluster
 * Doctor. The status bar, Overview and the Map all read this: one vocabulary, one number.
 */
export function useClusterHealth(cluster: string | null | undefined, namespace?: string | null, enabled = true) {
  return useQuery({
    queryKey: healthKey(cluster ?? "", namespace),
    queryFn: () => api.workloadHealth(cluster!, namespace),
    enabled: Boolean(cluster) && enabled,
    refetchInterval: HEALTH_REFRESH_MS,
  });
}

/** "9 failing", "2 degraded", "9 failing, 2 degraded" or "All healthy". */
export function healthLabel(h: { failing: number; degraded: number; total: number }): string {
  if (h.total === 0) return "No workloads";
  const parts = [h.failing ? `${h.failing} failing` : "", h.degraded ? `${h.degraded} degraded` : ""].filter(Boolean);
  return parts.length ? parts.join(", ") : "All healthy";
}
