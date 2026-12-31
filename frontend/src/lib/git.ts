import { json, query, request } from "@/lib/api";

/** Git connections and the commits behind a workload (ADR 0051). */
export type GitProvider = "github" | "gitlab";

export type GitConnection = {
  id: string;
  name: string;
  provider: GitProvider;
  host: string;
  token_set: boolean;
  token_hint: string;
  owners: string[];
  /** Every repository the token can see. Reading only. */
  all_repositories: boolean;
  /** The clusters whose GitOps apps may use it. Empty: none. */
  clusters: string[];
  namespaces: string[];
  pull_requests: boolean;
  login: string | null;
  created_by: string;
  updated_at: string;
};

export type GitConnectionIn = {
  name: string;
  provider: GitProvider;
  host: string;
  token?: string;
  owners: string[];
  all_repositories: boolean;
  clusters: string[];
  namespaces: string[];
  pull_requests: boolean;
};

/** The namespaces of a cluster whose GitOps apps KubeiQ believes. */
export type GitOpsTrust = { cluster_id: string; namespaces: string[]; changed: boolean };
export const DEFAULT_TRUSTED = ["argocd", "flux-system"];

export type GitTest = { ok: boolean; message: string; login: string | null };

export type GitCommit = { sha: string; title: string; author: string | null; at: string | null; url: string | null };
export type GitPull = { number: number; title: string; url: string; author: string | null; state: "open" | "merged" | "closed"; merged_at: string | null };
export type GitBehind = { commit: GitCommit; pull: GitPull | null; provider: GitProvider };
export type RecentCommits = { connected: boolean; repo: string | null; path: string | null; commits: GitBehind[]; note: string | null };

export const PROVIDER_NAME: Record<GitProvider, string> = { github: "GitHub", gitlab: "GitLab" };

/** GitHub says pull request, GitLab merge request. */
export const pullWord = (provider: GitProvider | string | null | undefined) => (provider === "gitlab" ? "merge request" : "pull request");
export const pullMark = (provider: GitProvider | string | null | undefined) => (provider === "gitlab" ? "!" : "#");

export const gitApi = {
  connections: () => request<GitConnection[]>("/api/v1/settings/git"),
  addConnection: (body: GitConnectionIn) => request<GitConnection>("/api/v1/settings/git", json("POST", body)),
  editConnection: (id: string, body: GitConnectionIn) => request<GitConnection>(`/api/v1/settings/git/${encodeURIComponent(id)}`, json("PUT", body)),
  removeConnection: (id: string) => request<void>(`/api/v1/settings/git/${encodeURIComponent(id)}`, json("DELETE")),
  testConnection: (id: string) => request<GitTest>(`/api/v1/settings/git/${encodeURIComponent(id)}/test`, json("POST")),
  trust: () => request<GitOpsTrust[]>("/api/v1/settings/git/trust"),
  saveTrust: (clusterId: string, namespaces: string[]) =>
    request<GitOpsTrust>("/api/v1/settings/git/trust", json("PUT", { cluster_id: clusterId, namespaces })),
  commits: (clusterId: string, namespace: string, kind: string, name: string) =>
    request<RecentCommits>(`/api/v1/git/commits?${query({ cluster_id: clusterId, namespace, kind, name })}`),
};

/** Fix as a pull request (ADR 0051). */
export type OpenedPull = {
  id: string;
  provider: GitProvider;
  repo: string;
  number: number;
  url: string;
  title: string;
  summary: string;
  username: string;
  state: "open" | "merged" | "closed";
  created_at: string;
  merged_at: string | null;
};
export type PullOffer = {
  available: boolean;
  /** Why not, when someone could change that. */
  reason: string | null;
  repo: string | null;
  provider: GitProvider | null;
  ask: { label: string; hint: string; secret: boolean; value?: string | null } | null;
  pulls: OpenedPull[];
};
export type PullProposal = {
  repo: string;
  provider: GitProvider;
  base: string;
  path: string;
  summary: string;
  diff: string;
  warnings: string[];
  /** The title and the text of the pull request, as they will be posted. */
  title: string;
  body: string;
  app: string;
  /** Of the file, the title and the text. Sent back to open exactly what was shown. */
  digest: string;
};

export const pullApi = {
  offer: (investigationId: string, incidentId: string) =>
    request<PullOffer>(`/api/v1/investigations/${investigationId}/pull-requests?${query({ incident_id: incidentId })}`),
  preview: (investigationId: string, incidentId: string, value?: string) =>
    request<PullProposal>(`/api/v1/investigations/${investigationId}/pull-requests/preview`, json("POST", { incident_id: incidentId, value })),
  open: (investigationId: string, incidentId: string, digest: string, value?: string) =>
    request<OpenedPull>(`/api/v1/investigations/${investigationId}/pull-requests`, json("POST", { incident_id: incidentId, digest, value })),
};
