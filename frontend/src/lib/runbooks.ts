import { json, request } from "@/lib/api";

/** A team's own steps for a kind of problem, or for an alert label (ADR 0058). */
export type Runbook = {
  id: string;
  title: string;
  match_kind: "problem" | "label";
  match_value: string;
  body: string;
  updated_by: string;
  updated_at: string;
};
export type RunbookInput = Pick<Runbook, "title" | "match_kind" | "match_value" | "body">;

export const MAX_RUNBOOK = 20_000;

/** Problems the built-in rules name often, offered while typing. Any other name works too. */
export const COMMON_PROBLEMS = [
  "CrashLoopBackOff",
  "OOMKilled",
  "ImagePullBackOff",
  "FailedScheduling",
  "ReadinessProbeFailed",
  "LivenessProbeFailed",
  "RolloutStuck",
  "NoReadyEndpoints",
  "NodeNotReady",
  "CertificateExpiring",
  "AutoscalerAtMax",
  "JobDeadlineExceeded",
];

export const runbooks = {
  list: () => request<Runbook[]>("/api/v1/runbooks"),
  add: (body: RunbookInput) => request<Runbook>("/api/v1/runbooks", json("POST", body)),
  save: (id: string, body: RunbookInput) => request<Runbook>(`/api/v1/runbooks/${encodeURIComponent(id)}`, json("PUT", body)),
  remove: (id: string) => request<void>(`/api/v1/runbooks/${encodeURIComponent(id)}`, json("DELETE")),
};
