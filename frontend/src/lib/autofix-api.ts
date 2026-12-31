import { json, request } from "@/lib/api";

/** Automatic fixes (ADR 0070): what an admin allows, and what KubeiQ did or asks to do. */
export type AutofixMode = "auto" | "approval";
export type AutofixKind = { id: string; name: string; when: string };
export type AutofixPolicy = { kind: string; mode: AutofixMode; production: boolean; set_by?: string; set_at?: string };
export type AutofixProject = { project_id: string; project: string; paused: string | null; policies: AutofixPolicy[] };
export type AutofixLimits = {
  enabled: boolean;
  per_cluster_per_hour: number;
  per_hour: number;
  approval_minutes: number;
  /** a memory limit is raised to at most this many times what it first was */
  memory_times: number;
  /** and never above this many Mi */
  memory_max_mi: number;
};
export type Autofix = AutofixLimits & {
  /** false: the environment forbids it, whatever is saved */
  allowed: boolean;
  changes_enabled: boolean;
  watch_enabled: boolean;
  kinds: AutofixKind[];
  projects: AutofixProject[];
  counts: { fixed: number; reverted: number; stuck: number; refused: number; rejected: number };
};
export type AutofixRun = {
  id: string;
  cluster_id: string;
  namespace: string;
  workload: string;
  kind: string;
  problem: string;
  summary: string;
  mode: AutofixMode;
  status: "pending" | "running" | "applied" | "fixed" | "reverted" | "stuck" | "refused" | "rejected" | "expired" | "gone" | "retry";
  detail: string | null;
  investigation_id: string | null;
  decided_by: string | null;
  created_at: string;
  finished_at: string | null;
  expires_at: string | null;
  confirm_name: string | null;
  can_decide: boolean;
};

export const autofixApi = {
  get: () => request<Autofix>("/api/v1/autofix"),
  save: (body: AutofixLimits) => request<Autofix>("/api/v1/autofix", json("PUT", body)),
  saveProject: (projectId: string, policies: AutofixPolicy[]) =>
    request<Autofix>(
      `/api/v1/autofix/projects/${projectId}`,
      json("PUT", policies.map(({ kind, mode, production }) => ({ kind, mode, production }))),
    ),
  resume: (projectId: string) => request<Autofix>(`/api/v1/autofix/projects/${projectId}/resume`, json("POST")),
  runs: (pending = false) => request<AutofixRun[]>(`/api/v1/autofix/runs${pending ? "?status=pending" : ""}`),
  decide: (id: string, approve: boolean, confirm?: string) =>
    request<AutofixRun>(`/api/v1/autofix/runs/${id}/decision`, json("POST", { approve, confirm })),
};
