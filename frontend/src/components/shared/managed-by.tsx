"use client";

import { useQuery } from "@tanstack/react-query";
import { useState } from "react";

import { StatusPill } from "@/components/manager/columns";
import { ProductLink } from "@/components/shared/product-link";
import { TimeAgo } from "@/components/ui";
import { gitApi, pullMark, pullWord } from "@/lib/git";
import { appHref, gitopsApi, healthStatus, OWNED_KINDS, ownerBelieved, repoName, shortRevision, syncStatus, TOOL_NAME, type GitOpsOwner } from "@/lib/gitops";

/** The GitOps app that delivers an object, asked for once per object and kept for a while. */
export function useGitOpsOwner(cluster: string, kind: string, namespace: string | null, name: string, enabled = true) {
  return useQuery({
    queryKey: ["gitops", "owner", cluster, kind, namespace, name],
    queryFn: () => gitopsApi.owner(cluster, kind, namespace, name),
    enabled: enabled && Boolean(namespace) && OWNED_KINDS.has(kind),
    staleTime: 30_000,
    retry: false,
  });
}

/** "Argo CD · shop-web", linked to the app, with its sync state when that is not fine. */
export function ManagedByLine({ cluster, owner, compact = true }: { cluster: string; owner: GitOpsOwner; /** On its own, without the note that explains the rest. */ compact?: boolean }) {
  const sync = syncStatus(owner.sync);
  const health = healthStatus(owner.health);
  const href = appHref(cluster, owner);
  return (
    <span className="flex flex-wrap items-center gap-x-2 gap-y-1">
      <span>
        {TOOL_NAME[owner.tool]}
        <span className="text-subtle"> · </span>
        <ProductLink href={href} className="text-accent hover:underline">
          {owner.name}
        </ProductLink>
      </span>
      {owner.drifted ? <StatusPill text="Differs from Git" tone="warning" /> : owner.sync !== "synced" && <StatusPill text={sync.label} tone={sync.tone} />}
      {owner.health !== "healthy" && owner.health !== "unknown" && <StatusPill text={health.label} tone={health.tone} />}
      {compact && owner.verified === false && <span className="basis-full text-[13px] text-subtle">Named by a label on this object only</span>}
      {compact && owner.note && <span className="basis-full text-[13px] text-subtle">{owner.note}</span>}
    </span>
  );
}

/**
 * Beside a diagnosis: who delivers the workload, and that a change made with kubectl will not
 * last. Renders nothing for a workload no GitOps tool manages.
 */
export function ManagedByNote({
  cluster,
  owner,
  workload,
  className = "",
}: {
  cluster: string;
  owner: GitOpsOwner | null | undefined;
  /** "Deployment/shop/web": lists the recent commits of its folder, when a Git connection covers it. */
  workload?: string;
  className?: string;
}) {
  if (!owner) return null;
  const revision = shortRevision(owner.revision);
  const where = [repoName(owner.repo), owner.path].filter(Boolean).join(" · ");
  const believed = ownerBelieved(owner);
  return (
    <div className={`flex flex-col gap-1.5 rounded-lg border border-border bg-bg px-4 py-3 text-sm ${className}`}>
      <div className="flex flex-wrap items-baseline gap-x-2 gap-y-1">
        <span className="font-semibold">Delivered from Git</span>
        <ManagedByLine cluster={cluster} owner={owner} compact={false} />
      </div>
      <p className="text-[13px] text-subtle">
        {TOOL_NAME[owner.tool]} applies what the repository says{where ? ` (${where})` : ""}
        {revision ? `, now at ${revision}` : ""}. A fix made with kubectl is undone at its next sync: make the change in the repository
      </p>
      {owner.message && (owner.sync === "failed" || owner.health === "degraded") && <p className="break-words text-[13px] text-muted">{owner.message}</p>}
      {owner.note && <p className="text-[13px] text-muted">{owner.note}</p>}
      {!believed && (
        <p className="text-[13px] text-muted">
          {owner.verified === false ? "Only a label on this object names this app" : `This app is not in one of the cluster's trusted GitOps namespaces`}. KubeiQ reads no commits and opens no
          pull requests for it
        </p>
      )}
      {workload && owner.repo && believed && <RecentCommits cluster={cluster} workload={workload} />}
    </div>
  );
}

/** The last commits in the folder a workload is delivered from, read only when asked for. */
function RecentCommits({ cluster, workload }: { cluster: string; workload: string }) {
  const [open, setOpen] = useState(false);
  const [kind, namespace, name] = workload.split("/");
  const commits = useQuery({
    queryKey: ["git", "commits", cluster, workload],
    queryFn: () => gitApi.commits(cluster, namespace, kind, name),
    enabled: open && Boolean(name),
    staleTime: 60_000,
    retry: false,
  });
  if (!name) return null;
  const data = commits.data;
  return (
    <details className="group text-[13px]" onToggle={(e) => setOpen(e.currentTarget.open)}>
      <summary className="cursor-pointer select-none text-accent hover:underline">Recent commits</summary>
      <div className="mt-2 flex flex-col gap-2">
        {commits.isPending && open && <p className="text-subtle">Reading the repository</p>}
        {commits.error && <p className="text-danger">{commits.error.message}</p>}
        {data && !data.connected && (
          <p className="text-subtle">{data.note ?? "No Git connection covers this repository. An admin can add one in Settings, Git"}</p>
        )}
        {data?.connected && data.note && <p className="text-warning">{data.note}</p>}
        {data?.connected && !data.note && data.commits.length === 0 && <p className="text-subtle">No commit touched this folder in the last 7 days</p>}
        {data?.commits.map(({ commit, pull, provider }) => (
          <div key={commit.sha} className="flex flex-col">
            <span className="flex flex-wrap items-baseline gap-x-2">
              {commit.url ? (
                <a href={commit.url} target="_blank" rel="noreferrer" className="font-mono text-accent hover:underline">
                  {commit.sha.slice(0, 7)}
                </a>
              ) : (
                <span className="font-mono">{commit.sha.slice(0, 7)}</span>
              )}
              <span className="min-w-0 break-words text-fg/90">{commit.title}</span>
            </span>
            <span className="text-subtle">
              {commit.author}
              {commit.at && (
                <>
                  {commit.author ? " · " : ""}
                  <TimeAgo value={commit.at} />
                </>
              )}
              {pull && (
                <>
                  {" · "}
                  <a href={pull.url} target="_blank" rel="noreferrer" className="text-accent hover:underline">
                    {pullWord(provider)} {pullMark(provider)}
                    {pull.number}
                  </a>
                </>
              )}
            </span>
          </div>
        ))}
      </div>
    </details>
  );
}
