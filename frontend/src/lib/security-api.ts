import { query, request } from "@/lib/api";

/** Runtime-aware ranking: what Kubescape's node agent knew at the last scan. */
export type RuntimeUse = {
  state: "not_installed" | "recording" | "ready" | "unreadable";
  note: string | null;
  profiled: number;
  workloads: number;
  loaded: number;
  not_loaded: number;
  unknown: number;
  loaded_by_severity: Record<string, number>;
};
export type InUse = { usage: RuntimeUse | null; command: string };

export const securityApi = {
  inUse: (clusterId: string) => request<InUse>(`/api/v1/security/in-use?${query({ cluster_id: clusterId })}`),
};
