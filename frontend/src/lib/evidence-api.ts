import { API_BASE_URL, query, request } from "@/lib/api";

/** Compliance evidence packs (ADR 0075, Enterprise): a mapping to evidence, never a verdict. */
export type EvidenceFramework = "nis2" | "dora" | "cra";
export type EvidenceCoverage = "evidence" | "partial" | "none";
export type EvidenceRequirement = { article: string; title: string; coverage: EvidenceCoverage; evidence: string[]; note: string };
export type EvidenceOverview = {
  licensed: boolean;
  disclaimer: string;
  frameworks: { id: EvidenceFramework; name: string; requirements: EvidenceRequirement[] }[];
};

export const evidenceApi = {
  overview: (days: number) => request<EvidenceOverview>(`/api/v1/compliance/evidence?${query({ days })}`),
  exportUrl: (framework: EvidenceFramework, days: number) => `${API_BASE_URL}/api/v1/compliance/evidence/export?${query({ framework, days })}`,
};
