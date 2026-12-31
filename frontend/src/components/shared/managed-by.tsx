"use client";

import { useQuery } from "@tanstack/react-query";

import { StatusPill } from "@/components/manager/columns";
import { ProductLink } from "@/components/shared/product-link";
import { appHref, gitopsApi, healthStatus, OWNED_KINDS, repoName, shortRevision, syncStatus, TOOL_NAME, type GitOpsOwner } from "@/lib/gitops";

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
export function ManagedByLine({ cluster, owner }: { cluster: string; owner: GitOpsOwner }) {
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
    </span>
  );
}

/**
 * Beside a diagnosis: who delivers the workload, and that a change made with kubectl will not
 * last. Renders nothing for a workload no GitOps tool manages.
 */
export function ManagedByNote({ cluster, owner, className = "" }: { cluster: string; owner: GitOpsOwner | null | undefined; className?: string }) {
  if (!owner) return null;
  const revision = shortRevision(owner.revision);
  const where = [repoName(owner.repo), owner.path].filter(Boolean).join(" · ");
  return (
    <div className={`flex flex-col gap-1.5 rounded-lg border border-border bg-bg px-4 py-3 text-sm ${className}`}>
      <div className="flex flex-wrap items-baseline gap-x-2 gap-y-1">
        <span className="font-semibold">Delivered from Git</span>
        <ManagedByLine cluster={cluster} owner={owner} />
      </div>
      <p className="text-[13px] text-subtle">
        {TOOL_NAME[owner.tool]} applies what the repository says{where ? ` (${where})` : ""}
        {revision ? `, now at ${revision}` : ""}. A fix made with kubectl is undone at its next sync: make the change in the repository
      </p>
      {owner.message && (owner.sync === "failed" || owner.health === "degraded") && <p className="break-words text-[13px] text-muted">{owner.message}</p>}
    </div>
  );
}
