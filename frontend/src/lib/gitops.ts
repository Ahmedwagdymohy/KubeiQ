import { query, request } from "@/lib/api";
import { GITOPS_APPS } from "@/lib/navigation";

/** What Argo CD and Flux deliver to a cluster (ADR 0050). */
export type GitOpsTool = "argocd" | "flux";
export type GitOpsSync = "synced" | "out_of_sync" | "progressing" | "failed" | "suspended" | "unknown";
export type GitOpsHealth = "healthy" | "progressing" | "degraded" | "suspended" | "missing" | "unknown";

export type GitOpsResource = {
  kind: string;
  namespace: string | null;
  name: string;
  group: string;
  sync: GitOpsSync;
  health: GitOpsHealth | null;
  message: string | null;
};

export type GitOpsApp = {
  tool: GitOpsTool;
  kind: "Application" | "Kustomization" | "HelmRelease";
  namespace: string;
  name: string;
  sync: GitOpsSync;
  health: GitOpsHealth;
  message: string | null;
  source: {
    kind: "git" | "helm" | "oci" | "bucket" | "unknown";
    repo: string | null;
    path: string | null;
    target: string | null;
    chart: string | null;
    values_files: string[];
  };
  revision: string | null;
  wanted: string | null;
  synced_at: string | null;
  target_namespace: string | null;
  resources: GitOpsResource[];
  resources_cut: boolean;
  history: { revision: string; at: string; started: string | null }[];
};

export type GitOpsApps = { tools: GitOpsTool[]; forbidden: GitOpsTool[]; apps: GitOpsApp[] };

/** The app that manages one object, and how that app is doing. */
export type GitOpsOwner = {
  tool: GitOpsTool;
  kind: GitOpsApp["kind"];
  namespace: string;
  name: string;
  sync: GitOpsSync;
  health: GitOpsHealth;
  message: string | null;
  repo: string | null;
  path: string | null;
  revision: string | null;
  synced_at: string | null;
  drifted: boolean;
  /** Missing on reports saved before these existed. False: KubeiQ reads no commits and opens no pull requests for this app. */
  trusted?: boolean;
  verified?: boolean;
  /** More than one app claims the object: which one this is. */
  note?: string | null;
};

/** Whether the app is believed about this object: it is in a trusted namespace and lists the object itself. */
export const ownerBelieved = (owner: GitOpsOwner) => owner.trusted !== false && owner.verified !== false;

export const gitopsApi = {
  apps: (clusterId: string, namespace: string | null) =>
    request<GitOpsApps>(`/api/v1/gitops/apps?${query({ cluster_id: clusterId, namespace: namespace || undefined })}`),
  owner: (clusterId: string, kind: string, namespace: string | null, name: string) =>
    request<GitOpsOwner | null>(`/api/v1/gitops/owner?${query({ cluster_id: clusterId, kind, namespace: namespace || undefined, name })}`),
};

export const TOOL_NAME: Record<GitOpsTool, string> = { argocd: "Argo CD", flux: "Flux" };

type Tone = "ok" | "warning" | "bad" | "done";

const SYNC: Record<GitOpsSync, { label: string; tone: Tone }> = {
  synced: { label: "Synced", tone: "ok" },
  out_of_sync: { label: "Out of sync", tone: "warning" },
  progressing: { label: "Syncing", tone: "warning" },
  failed: { label: "Sync failed", tone: "bad" },
  suspended: { label: "Suspended", tone: "done" },
  unknown: { label: "Unknown", tone: "done" },
};

const HEALTH: Record<GitOpsHealth, { label: string; tone: Tone }> = {
  healthy: { label: "Healthy", tone: "ok" },
  progressing: { label: "Progressing", tone: "warning" },
  degraded: { label: "Degraded", tone: "bad" },
  suspended: { label: "Suspended", tone: "done" },
  missing: { label: "Missing", tone: "bad" },
  unknown: { label: "Unknown", tone: "done" },
};

export const syncStatus = (sync: GitOpsSync) => SYNC[sync] ?? SYNC.unknown;
export const healthStatus = (health: GitOpsHealth) => HEALTH[health] ?? HEALTH.unknown;

/** Kinds the owner of which can be looked up. */
export const OWNED_KINDS = new Set(["Deployment", "StatefulSet", "DaemonSet", "Service", "ConfigMap", "Ingress", "Job", "CronJob"]);

/** A revision as people say it: seven characters of a commit, a chart version as it is. */
export function shortRevision(revision: string | null): string | null {
  if (!revision) return null;
  const commit = /(?:sha1|sha256):([0-9a-f]{7,64})/.exec(revision)?.[1] ?? (/^[0-9a-f]{40,64}$/.test(revision) ? revision : null);
  return commit ? commit.slice(0, 7) : revision;
}

/** "github.com/acme/deploy" from any way a repository is written. */
export function repoName(repo: string | null): string | null {
  if (!repo) return null;
  return repo
    .replace(/^[a-z+]+:\/\//, "")
    .replace(/^git@/, "")
    .replace(/\.git$/, "")
    .replace(":", "/");
}

/** The repository's page, when its address is one a browser can open. */
export function repoHref(repo: string | null): string | null {
  return repo && /^https:\/\//.test(repo) ? repo.replace(/\.git$/, "") : null;
}

export function appHref(cluster: string, app: { namespace: string; name: string; kind: string }): string {
  return `/manager?${new URLSearchParams({ cluster, kind: GITOPS_APPS, name: `${app.kind}:${app.name}`, in: app.namespace })}`;
}

/** Needs attention first: failed, then out of sync or degraded, then the rest by name. */
export function appRank(app: GitOpsApp): number {
  if (app.sync === "failed" || app.health === "degraded" || app.health === "missing") return 0;
  if (app.sync === "out_of_sync" || app.sync === "progressing" || app.health === "progressing") return 1;
  return 2;
}
