"use client";

import { useQuery, type UseQueryResult } from "@tanstack/react-query";
import Link from "next/link";

import { ChevronIcon, StethoscopeIcon } from "@/components/icons";
import { control, secondaryButton } from "@/components/settings/fields";
import { EmptyState, ErrorState, Skeleton, SkeletonRows } from "@/components/states";
import { Command, CommandBar, Dot } from "@/components/ui";
import { healthLabel, useClusterHealth } from "@/hooks/use-cluster-health";
import { useAllNamespaces, useMe } from "@/hooks/use-me";
import { api, type Cluster, type UnhealthyWorkload } from "@/lib/api";

/** Connection only: whether workloads are healthy is a separate fact (see SuggestedScopes). */
function connection(cluster: Cluster): { label: string; ok: boolean } {
  if (!cluster.status?.reachable) return { label: "Unreachable", ok: false };
  if (cluster.status.can_read === false) return { label: "No access", ok: false };
  return { label: "Connected", ok: true };
}

/** Shown wherever a scan would start when there is no cluster to scan. */
export function NoCluster({ className = "" }: { className?: string }) {
  const admin = useMe().data?.role === "admin";
  return (
    <EmptyState
      className={className}
      title="No Cluster Connected"
      text={admin ? "Connect a cluster and Cluster Doctor can check it" : "Ask an admin to connect a cluster or add you to a project"}
      action={
        admin && (
          <Link href="/settings#clusters" className={secondaryButton}>
            Connect a Cluster
          </Link>
        )
      }
    />
  );
}

type Props = {
  clusters: UseQueryResult<Cluster[]>;
  /** The cluster in scope (picked in the top bar). */
  cluster: Cluster | null;
  namespace: string;
  running: boolean;
  onNamespace: (namespace: string) => void;
  onInvestigate: (namespace: string) => void;
};

/** What to scan, as the page's command bar: one namespace or all of the cluster in scope, and Investigate. */
export function ScanBar({ clusters, cluster, namespace, running, onNamespace, onInvestigate }: Props) {
  const id = cluster?.id ?? null;
  const namespaces = useQuery({
    queryKey: ["namespaces", id],
    queryFn: () => api.namespaces(id!),
    enabled: Boolean(id),
  });
  const allNamespaces = useAllNamespaces(id, "investigate");
  // Users limited to some namespaces start with their first one instead of "All namespaces".
  const effective = allNamespaces ? namespace : namespace || (namespaces.data?.[0] ?? "");
  // A scan on screen may be of a namespace that is gone since; keep it selectable.
  const options = namespaces.data ?? [];
  const listed = effective && !options.includes(effective) ? [effective, ...options] : options;

  if (clusters.isPending)
    return (
      <CommandBar flush>
        <Skeleton className="mx-2 h-8 w-64" />
      </CommandBar>
    );
  if (clusters.error) return <ErrorState title="Clusters did not load" error={clusters.error} onRetry={() => clusters.refetch()} className="border-y border-border py-8" />;
  if (!cluster) return null;

  const state = connection(cluster);
  return (
    <CommandBar
      flush
      end={
        !state.ok && (
          <span title={cluster.status?.error ?? undefined} className="text-danger">
            {cluster.name}: {state.label}
          </span>
        )
      }
    >
      <label className="flex items-center gap-2 px-2 text-sm text-muted">
        Namespace
        {namespaces.isPending ? (
          <Skeleton className="h-8 w-44" />
        ) : (
          <select value={effective} onChange={(e) => onNamespace(e.target.value)} className={`${control} max-w-56`}>
            {allNamespaces && <option value="">All namespaces</option>}
            {listed.map((ns) => (
              <option key={ns} value={ns}>
                {ns}
              </option>
            ))}
          </select>
        )}
      </label>
      {namespaces.error && (
        <button type="button" onClick={() => namespaces.refetch()} className="text-sm font-medium text-accent hover:underline">
          Namespaces did not load. Try Again
        </button>
      )}
      <Command icon={<StethoscopeIcon />} onClick={() => onInvestigate(effective)} disabled={running || !state.ok || (!allNamespaces && !effective)}>
        {running ? "Investigating" : effective ? "Investigate Namespace" : "Investigate Cluster"}
      </Command>
    </CommandBar>
  );
}

type Scope = { namespace: string; failing: number; degraded: number };

function scopesOf(unhealthy: UnhealthyWorkload[]): Scope[] {
  const byNamespace = new Map<string, Scope>();
  for (const w of unhealthy) {
    const scope = byNamespace.get(w.namespace) ?? { namespace: w.namespace, failing: 0, degraded: 0 };
    if (w.status === "failing") scope.failing += 1;
    else scope.degraded += 1;
    byNamespace.set(w.namespace, scope);
  }
  return [...byNamespace.values()].sort(
    (a, b) => b.failing - a.failing || b.degraded - a.degraded || a.namespace.localeCompare(b.namespace),
  );
}

const SHOWN = 6;

/**
 * Where a scan is worth starting: the namespaces of the cluster in scope that have failing or
 * degraded workloads right now. One click scans that namespace.
 */
export function SuggestedScopes({
  cluster,
  running,
  onScan,
}: {
  cluster: Cluster;
  running: boolean;
  onScan: (namespace: string) => void;
}) {
  const usable = connection(cluster).ok;
  const health = useClusterHealth(cluster.id, null, usable);
  const allNamespaces = useAllNamespaces(cluster.id);

  if (!usable) {
    return (
      <p className="text-sm text-muted">
        <span className="font-medium text-fg">{cluster.name}</span> cannot be checked right now: {connection(cluster).label.toLowerCase()}
      </p>
    );
  }
  if (health.isPending) return <SkeletonRows rows={3} className="w-full max-w-lg" />;
  if (health.error || !health.data) {
    return (
      <p className="text-sm text-muted">
        Workload health did not load.{" "}
        <button type="button" onClick={() => health.refetch()} className="font-medium text-accent hover:underline">
          Try Again
        </button>
      </p>
    );
  }

  const data = health.data;
  const scopes = scopesOf(data.unhealthy);
  if (scopes.length === 0) {
    return (
      <p className="flex items-center gap-2 text-sm text-muted">
        <Dot tone="healthy" />
        {data.total === 0 ? "No workloads found on this cluster" : `All ${data.total} workloads are healthy right now`}
      </p>
    );
  }

  return (
    <div className="flex w-full max-w-lg flex-col gap-3">
      <div className="flex flex-col gap-0.5">
        <h3 className="text-sm font-semibold text-fg">Where to Look</h3>
        <p className="text-sm text-muted">
          {healthLabel(data)} of {data.total} workload{data.total === 1 ? "" : "s"} on {cluster.name}
        </p>
      </div>
      <ul className="flex flex-col gap-2">
        {scopes.slice(0, SHOWN).map((scope) => (
          <li key={scope.namespace}>
            <button
              type="button"
              disabled={running}
              onClick={() => onScan(scope.namespace)}
              aria-label={`Investigate namespace ${scope.namespace}: ${healthLabel({ ...scope, total: 1 })}`}
              className="group flex w-full items-center gap-3 rounded-lg border border-border bg-bg px-3.5 py-2.5 text-left transition-colors hover:border-control hover:bg-surface disabled:cursor-not-allowed disabled:opacity-50"
            >
              <Dot tone={scope.failing ? "critical" : "warning"} label={scope.failing ? "Failing" : "Degraded"} />
              <span className="min-w-0 flex-1 truncate font-mono text-[13px] text-fg">{scope.namespace}</span>
              <span className="shrink-0 text-sm">
                {scope.failing > 0 && <span className="text-danger">{scope.failing} failing</span>}
                {scope.failing > 0 && scope.degraded > 0 && <span className="text-subtle">, </span>}
                {scope.degraded > 0 && <span className="text-warning">{scope.degraded} degraded</span>}
              </span>
              <ChevronIcon className="shrink-0 text-subtle transition-colors group-hover:text-fg" />
            </button>
          </li>
        ))}
      </ul>
      {(scopes.length > SHOWN || (allNamespaces && scopes.length > 1)) && (
        <p className="text-sm text-muted">
          {scopes.length > SHOWN && `${scopes.length - SHOWN} more namespace${scopes.length - SHOWN === 1 ? "" : "s"} with problems. `}
          {allNamespaces && (
            <button type="button" disabled={running} onClick={() => onScan("")} className="font-medium text-accent hover:underline disabled:opacity-50">
              Investigate the Whole Cluster
            </button>
          )}
        </p>
      )}
    </div>
  );
}
