import { query, request, type Change } from "@/lib/api";

/** Deployment verification (ADR 0052): a rollout and whether the workload stayed healthy. */
export type RolloutVerdict = "watching" | "healthy" | "regressed" | "inconclusive";

export type Rollout = {
  id: string;
  cluster_id: string;
  namespace: string;
  workload: string; // "Deployment/shop/web"
  at: string;
  verdict: RolloutVerdict;
  detail: string | null;
  title: string;
  details: Change["details"];
  via: string | null;
  source: Change["source"];
  decided_at: string | null;
};

export const VERDICT: Record<RolloutVerdict, { label: string; tone: "ok" | "warning" | "bad" | "done" }> = {
  watching: { label: "Watching", tone: "done" },
  healthy: { label: "Healthy", tone: "ok" },
  regressed: { label: "Regressed", tone: "bad" },
  inconclusive: { label: "Could not tell", tone: "warning" },
};

export const rolloutsApi = {
  list: (cluster: string, namespace?: string | null, workload?: string) =>
    request<Rollout[]>(`/api/v1/rollouts?${query({ cluster_id: cluster, namespace: namespace || undefined, workload })}`),
};
