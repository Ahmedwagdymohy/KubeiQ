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
  pull_requests: boolean;
};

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
  commits: (clusterId: string, namespace: string, kind: string, name: string) =>
    request<RecentCommits>(`/api/v1/git/commits?${query({ cluster_id: clusterId, namespace, kind, name })}`),
};
