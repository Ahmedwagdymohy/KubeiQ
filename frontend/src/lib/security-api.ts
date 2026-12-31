import { json, query, request } from "@/lib/api";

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

/** Supply chain (ADR 0073): running images, their signatures, SBOMs and VEX. */
export type SignatureState = "verified" | "unsigned" | "other_digest" | "untrusted" | "no_signer" | "unreadable";
export type SignatureCheck = { state: SignatureState; signer: string | null; detail: string | null; checked_at: string };
export type RunningImage = { image: string; digest: string | null; pinned: boolean; namespaces: string[]; pods: number; check: SignatureCheck | null };
export type Supply = { images: RunningImage[]; problem: string | null; signers: number; can_verify: boolean; cosign: string; statements: number };
export type SignerIn = { name: string; images: string; public_key?: string | null; identity?: string | null; issuer?: string | null; transparency_log: boolean };
export type Signer = SignerIn & { id: string; created_by: string; created_at: string };
export type VexDocument = { document: string; name: string; author: string; statements: number; settled: number; uploaded_by: string; created_at: string };
export type SbomFormat = "cyclonedx" | "spdx-json";

export const supplyApi = {
  get: (clusterId: string) => request<Supply>(`/api/v1/security/supply?${query({ cluster_id: clusterId })}`),
  verify: (clusterId: string) => request<Supply>(`/api/v1/security/supply/verify?${query({ cluster_id: clusterId })}`, { method: "POST" }),
  /** Asked for, not linked to: KubeiQ pulls the image, which can take minutes. One at a time. */
  sbom: (clusterId: string, image: string, format: SbomFormat) =>
    request<unknown>(`/api/v1/security/supply/sbom?${query({ cluster_id: clusterId, image })}`, json("POST", { image, format })),
  signers: () => request<Signer[]>("/api/v1/security/supply/signers"),
  addSigner: (body: SignerIn) => request<Signer>("/api/v1/security/supply/signers", json("POST", body)),
  removeSigner: (id: string) => request<void>(`/api/v1/security/supply/signers/${id}`, { method: "DELETE" }),
  vex: () => request<VexDocument[]>("/api/v1/security/supply/vex"),
  addVex: (text: string) => request<VexDocument>("/api/v1/security/supply/vex", { method: "POST", body: text }),
  removeVex: (document: string) => request<void>(`/api/v1/security/supply/vex/${document}`, { method: "DELETE" }),
};

/** Policy Management (ADR 0074): the cluster's admission policies, and drafts. Nothing is applied. */
export type PolicyEngine = "kyverno" | "gatekeeper" | "kubernetes";
export type PolicyAction = "enforce" | "audit" | "warn" | "off";
export type AdmissionPolicy = {
  engine: PolicyEngine;
  kind: string;
  name: string;
  namespace: string | null;
  title: string;
  category: string;
  description: string;
  action: PolicyAction;
  violations: number | null;
  ready: boolean | null;
  legacy: boolean;
};
export type PolicyViolation = { engine: PolicyEngine; policy: string; rule: string; message: string; target: { kind: string; name: string; namespace: string | null } };
export type PolicyExceptionRow = {
  engine: PolicyEngine;
  name: string;
  namespace: string | null;
  policies: string[];
  expires_at: string | null;
  state: "expired" | "soon" | "ok" | "none";
  removed_by_engine: boolean;
  created_at: string | null;
};
export type Admission = {
  engines: { kyverno: boolean; kyverno_cel: string | null; gatekeeper: boolean; kubernetes: boolean };
  policies: AdmissionPolicy[];
  violations: PolicyViolation[];
  exceptions: PolicyExceptionRow[];
  notes: string[];
  problem: string | null;
  can_propose: boolean;
};
export type PolicyTemplate = { id: string; title: string; why: string; values: string | null; example: string | null; pack: "baseline" | "ai" };
export type PolicyDraft = { filename: string; yaml: string; notes: string[] };
export type PolicyDraftIn = { template: string; engine: "kyverno" | "kubernetes"; enforce: boolean; values: string[]; labels: Record<string, string> };
export type PolicyExceptionIn = { policy: string; kind: string; namespace: string; names: string[]; days: number; reason: string };

export const admissionApi = {
  get: (clusterId: string) => request<Admission>(`/api/v1/security/admission?${query({ cluster_id: clusterId })}`),
  templates: () => request<PolicyTemplate[]>("/api/v1/security/admission/templates"),
  draft: (clusterId: string, body: PolicyDraftIn) => request<PolicyDraft>(`/api/v1/security/admission/draft?${query({ cluster_id: clusterId })}`, json("POST", body)),
  exception: (clusterId: string, body: PolicyExceptionIn) =>
    request<PolicyDraft>(`/api/v1/security/admission/exception?${query({ cluster_id: clusterId })}`, json("POST", body)),
  propose: (clusterId: string, body: { title: string; filename: string; yaml: string }) =>
    request<{ url: string }>(`/api/v1/security/admission/propose?${query({ cluster_id: clusterId })}`, json("POST", body)),
};

/** AI workloads (ADR 0076): MCP servers, agents and model servers, and what each could reach. */
export type AiRole = "mcp-server" | "agent" | "model-server" | "gpu";
export type PostureCheck = { id: string; severity: "critical" | "high" | "medium" | "low"; title: string; detail: string; fix: string; fix_yaml: string | null };
export type AiWorkload = {
  kind: string;
  name: string;
  namespace: string;
  role: AiRole;
  why: string;
  images: string[];
  gpus: number;
  service_account: string;
  exposed: boolean;
  secrets: number;
  checks: PostureCheck[];
};
export type AiPosture = {
  workloads: AiWorkload[];
  declared: { kind: string; name: string; namespace: string | null; role: AiRole }[];
  notes: string[];
  problem: string | null;
};

export const aiPostureApi = {
  get: (clusterId: string) => request<AiPosture>(`/api/v1/security/ai?${query({ cluster_id: clusterId })}`),
};
