// MCP (ADR 0054): connected AI tools, context files, the consent page and change proposals.
import { json, query, request, type Fix, type FixReview } from "@/lib/api";

/** An AI tool a person connected by signing in from the tool. */
export type Connection = {
  id: string;
  client_name: string;
  created_at: string;
  last_used_at: string | null;
  expires_at: string;
};

export type ContextKind = "claude" | "claude-skill" | "cursor";

/** A file that tells a coding agent when and how to use KubeiQ's tools. */
export type ContextFile = { kind: ContextKind; path: string; content: string; append: boolean };

/** What an AI tool sent to the consent page, as the page's own address holds it. */
export type OAuthAsk = {
  client_id: string;
  redirect_uri: string;
  response_type: string;
  code_challenge: string;
  code_challenge_method: string;
  state?: string;
  resource?: string;
};

export type Consent = {
  client_name: string;
  returns_to: string;
  username: string;
  registered_at: string;
  connected_days: number;
};

/** A change an AI tool proposed for a person to review. `reason` is the tool's own text. */
export type Proposal = {
  id: string;
  investigation_id: string;
  incident_id: string;
  cluster_id: string;
  namespace: string;
  target: string;
  summary: string;
  reason: string;
  username: string;
  via: string;
  status: "open" | "applied" | "rejected" | "expired";
  fix_id: string | null;
  decided_by: string | null;
  decided_at: string | null;
  created_at: string;
  expires_at: string;
  can_decide: boolean;
};

export const mcp = {
  connections: () => request<Connection[]>("/api/v1/me/connections"),
  removeConnection: (id: string) => request<void>(`/api/v1/me/connections/${id}`, json("DELETE")),
  contextFiles: () => request<ContextFile[]>("/api/v1/mcp/context"),
  consent: (ask: OAuthAsk) => request<Consent>(`/api/v1/oauth/authorize?${query(ask)}`),
  decide: (ask: OAuthAsk, allow: boolean) =>
    request<{ redirect_to: string }>("/api/v1/oauth/authorize", json("POST", { ...ask, allow })),
  proposals: (filters: { status?: Proposal["status"]; investigation_id?: string; incident_id?: string }) =>
    request<Proposal[]>(`/api/v1/proposals?${query(filters)}`),
  openProposals: () => request<{ open: number }>("/api/v1/proposals/count"),
  reviewProposal: (id: string) => request<FixReview>(`/api/v1/proposals/${id}/review`, json("POST")),
  applyProposal: (id: string, confirm?: string) => request<Fix>(`/api/v1/proposals/${id}/apply`, json("POST", { confirm })),
  rejectProposal: (id: string) => request<Proposal>(`/api/v1/proposals/${id}/reject`, json("POST")),
};
