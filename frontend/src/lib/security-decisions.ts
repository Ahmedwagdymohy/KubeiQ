// Cluster Security: accepting a result for a while, the fixes that close the most, and the weekly
// message about them (ADR 0057).
import { json, query, request, type SecurityAccepted, type SecuritySeverity, type SecurityTarget } from "@/lib/api";

export type Acceptance = {
  id: string;
  kind: "finding" | "vulnerability";
  scope: SecurityAccepted["scope"];
  namespace: string | null;
  target: SecurityTarget | null;
  checks: string[];
  vulnerability: string | null;
  image: string | null;
  severity: SecuritySeverity;
  title: string;
  reason: string;
  by: string;
  at: string;
  until: string;
  state: "active" | "expired" | "ended";
  ended_at: string | null;
  ended_by: string | null;
  /** Results of the latest scan it covers, among those you may see. */
  covers: number;
};

export type AcceptBody = { reason: string; expires_at: string } & (
  | { kind: "finding"; key: string; whole_namespace: boolean }
  | { kind: "vulnerability"; vulnerability: string; image: string; namespace: string | null }
);

export type FixGroup = {
  key: string;
  kind: "image" | "setting";
  title: string;
  closes: number;
  severities: Record<SecuritySeverity, number>;
  severity: SecuritySeverity;
  targets: SecurityTarget[];
  targets_total: number;
  remediation: string;
  image: string | null;
  packages: { package: string; installed: string; fixed: string; closes: number }[];
  finding: string | null;
};

export type Digest = {
  enabled: boolean;
  weekday: number;
  hour: number;
  timezone: string;
  next_run_at: string | null;
  last_sent_at: string | null;
  channels: number;
};

const base = "/api/v1/security";

export const decisions = {
  acceptances: (clusterId: string) => request<Acceptance[]>(`${base}/acceptances?${query({ cluster_id: clusterId })}`),
  accept: (clusterId: string, body: AcceptBody) => request<Acceptance>(`${base}/acceptances`, json("POST", { cluster_id: clusterId, ...body })),
  end: (clusterId: string, id: string) => request<void>(`${base}/acceptances/${encodeURIComponent(id)}?${query({ cluster_id: clusterId })}`, { method: "DELETE" }),
  fixes: (clusterId: string) => request<FixGroup[]>(`${base}/fixes?${query({ cluster_id: clusterId })}`),
  digest: () => request<Digest>(`${base}/digest`),
  saveDigest: (body: Pick<Digest, "enabled" | "weekday" | "hour" | "timezone">) => request<Digest>(`${base}/digest`, json("PUT", body)),
};

/** Everything that shows results, so an acceptance moves them at once. */
export const RESULT_KEYS = ["security-overview", "security-findings", "security-vulnerabilities", "security-acceptances", "security-fixes"];
