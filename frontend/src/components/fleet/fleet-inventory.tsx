"use client";

import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";

import { RefreshIcon } from "@/components/icons";
import { METHOD_LABEL } from "@/components/settings/cluster-dialog";
import { secondaryButton } from "@/components/settings/fields";
import { ErrorState, Skeleton, SkeletonRows } from "@/components/states";
import { useToast } from "@/components/toast";
import { Dot } from "@/components/ui";
import { healthLabel, useClusterHealth } from "@/hooks/use-cluster-health";
import { fleetApi, type Addon, type AddonSlot, type ClusterInventory } from "@/lib/fleet-api";

const KEY = ["fleet-inventory"];
const th = "whitespace-nowrap px-3 py-2 text-left font-normal first:pl-4 last:pr-4";
const td = "px-3 py-2.5 align-top first:pl-4 last:pr-4";
const unknown = <span className="text-subtle">Not known</span>;

/** "v1.16.2", or the two versions a cluster runs side by side. */
const versionsOf = (a: Addon) => a.versions.join(", ");

/**
 * One row per cluster: how it is connected, its Kubernetes version, where it runs, its nodes and
 * workload health. Then the add-ons found in each, side by side, so a cluster that is behind or
 * missing one stands out.
 */
export function FleetInventory() {
  const client = useQueryClient();
  const inventory = useQuery({ queryKey: KEY, queryFn: () => fleetApi.inventory(), staleTime: 60_000 });
  const [busy, setBusy] = useState(false);
  const toast = useToast();
  // Refresh asks the clusters again; the page's own load may use what was read a minute ago.
  const refresh = async () => {
    setBusy(true);
    try {
      client.setQueryData(KEY, await fleetApi.inventory(true));
    } catch (error) {
      toast.error(error instanceof Error ? error.message : "The inventory did not refresh");
    } finally {
      setBusy(false);
    }
  };

  if (inventory.isPending) return <SkeletonRows rows={6} />;
  if (inventory.isError) return <ErrorState title="The inventory did not load" error={inventory.error} onRetry={() => inventory.refetch()} />;
  const { clusters, slots } = inventory.data;
  const whole = clusters.filter((c) => !c.limited);

  return (
    <div className="flex flex-col gap-8">
      <section className="flex flex-col gap-3">
        <div className="flex items-center gap-3">
          <p className="mr-auto text-sm text-muted">
            {clusters.length} {clusters.length === 1 ? "cluster" : "clusters"}, read live
          </p>
          <button type="button" onClick={refresh} disabled={busy || inventory.isFetching} className={secondaryButton}>
            <RefreshIcon /> Refresh
          </button>
        </div>
        <div className="overflow-x-auto rounded-lg border border-border">
          <table className="w-full min-w-[760px] text-sm">
            <thead>
              <tr className="border-b border-border text-[13px] text-subtle">
                <th className={th}>Cluster</th>
                <th className={th}>Connection</th>
                <th className={th}>Kubernetes</th>
                <th className={th}>Runs on</th>
                <th className={th}>Nodes</th>
                <th className={th}>Workloads</th>
                <th className={th}>Add-ons</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-border">
              {clusters.map((c) => (
                <ClusterRow key={c.cluster_id} cluster={c} />
              ))}
            </tbody>
          </table>
        </div>
        {clusters.some((c) => c.limited) && (
          <p className="text-[13px] text-subtle">Nodes and add-ons belong to the whole cluster. They show for clusters where a project gives you every namespace</p>
        )}
      </section>

      {whole.some((c) => c.addons) && <AddonMatrix clusters={whole} slots={slots} />}
    </div>
  );
}

function ClusterRow({ cluster: c }: { cluster: ClusterInventory }) {
  const health = useClusterHealth(c.cluster_id, null, c.reachable);
  return (
    <tr>
      <td className={td}>
        <span className="flex items-center gap-2">
          <Dot tone={c.reachable ? "healthy" : "critical"} label={c.reachable ? "Connected" : "Unreachable"} />
          <span className="font-mono text-[13px] font-medium">{c.name}</span>
        </span>
        {c.error && <span className={`mt-1 block max-w-md text-[13px] ${c.reachable ? "text-warning" : "text-danger"}`}>{c.error}</span>}
      </td>
      <td className={`${td} whitespace-nowrap text-muted`}>{METHOD_LABEL[c.method] ?? c.method}</td>
      <td className={`${td} whitespace-nowrap tabular-nums`}>{c.version ?? unknown}</td>
      <td className={`${td} whitespace-nowrap`}>{c.provider ?? unknown}</td>
      <td className={`${td} whitespace-nowrap tabular-nums`}>
        {c.nodes === null ? (
          unknown
        ) : c.nodes_ready === c.nodes ? (
          c.nodes
        ) : (
          <span className="text-warning">
            {c.nodes_ready} of {c.nodes} ready
          </span>
        )}
      </td>
      <td className={`${td} whitespace-nowrap`}>
        {!c.reachable ? (
          unknown
        ) : health.data ? (
          <span className={health.data.failing ? "text-danger" : health.data.degraded ? "text-warning" : health.data.total ? "text-healthy" : "text-muted"}>
            {healthLabel(health.data)}
            {health.data.total > 0 && (health.data.failing > 0 || health.data.degraded > 0) && <span className="text-subtle"> of {health.data.total}</span>}
          </span>
        ) : health.isError ? (
          unknown
        ) : (
          <Skeleton className="h-4 w-20" />
        )}
      </td>
      <td className={`${td} whitespace-nowrap tabular-nums`}>{c.addons === null ? unknown : c.addons.length === 0 && !c.complete ? unknown : `${c.addons.length} found`}</td>
    </tr>
  );
}

type MatrixRow = { id: string; label: string; of: (c: ClusterInventory) => Addon[] };

/** The slots every cluster answers, then every other add-on found anywhere, by name. */
function matrixRows(clusters: ClusterInventory[], slots: AddonSlot[]): MatrixRow[] {
  const slotIds = new Set(slots.map((s) => s.id));
  const others = new Map<string, string>();
  for (const c of clusters) for (const a of c.addons ?? []) if (!slotIds.has(a.slot)) others.set(a.id, a.name);
  return [
    ...slots.map((s) => ({ id: s.id, label: s.label, of: (c: ClusterInventory) => (c.addons ?? []).filter((a) => a.slot === s.id) })),
    ...[...others.entries()]
      .sort((a, b) => a[1].localeCompare(b[1]))
      .map(([id, label]) => ({ id, label, of: (c: ClusterInventory) => (c.addons ?? []).filter((a) => a.id === id) })),
  ];
}

/** What a cell says, as one string, to tell whether clusters agree. */
const cellText = (found: Addon[]) => found.map((a) => `${a.id} ${versionsOf(a)}`).join("; ");

function AddonMatrix({ clusters, slots }: { clusters: ClusterInventory[]; slots: AddonSlot[] }) {
  const rows = matrixRows(clusters, slots);
  const readable = clusters.filter((c) => c.addons !== null);
  return (
    <section className="flex flex-col gap-3">
      <div className="flex flex-col gap-1">
        <h2 className="font-semibold">Add-ons</h2>
        <p className="text-sm text-muted">Recognised by the image a workload runs. The version is that image&apos;s tag</p>
      </div>
      <div className="overflow-x-auto rounded-lg border border-border">
        <table className="w-full text-sm">
          <thead>
            <tr className="border-b border-border text-[13px] text-subtle">
              <th className={`${th} w-56`}>Add-on</th>
              {clusters.map((c) => (
                <th key={c.cluster_id} className={`${th} font-mono`}>
                  {c.name}
                </th>
              ))}
            </tr>
          </thead>
          <tbody className="divide-y divide-border">
            {rows.map((row) => {
              const differs = readable.length > 1 && new Set(readable.map((c) => cellText(row.of(c)))).size > 1;
              return (
                <tr key={row.id}>
                  <th scope="row" className={`${td} whitespace-nowrap text-left font-medium`}>
                    {row.label}
                    {differs && <span className="ml-2 text-xs font-normal text-warning">Differs</span>}
                  </th>
                  {clusters.map((c) => (
                    <td key={c.cluster_id} className={td}>
                      <AddonCell cluster={c} found={row.of(c)} slot={slots.some((s) => s.id === row.id)} />
                    </td>
                  ))}
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
      <p className="max-w-3xl text-[13px] text-subtle">
        Not found means no Deployment, DaemonSet or StatefulSet in the cluster runs its image. An add-on your cloud runs outside the cluster cannot be seen from here
      </p>
    </section>
  );
}

function AddonCell({ cluster, found, slot }: { cluster: ClusterInventory; found: Addon[]; slot: boolean }) {
  if (found.length === 0) return cluster.addons === null || !cluster.complete ? unknown : <span className="text-subtle">Not found</span>;
  return (
    <ul className="flex flex-col gap-1">
      {found.map((a) => (
        <li key={a.id} title={[a.where && `Found in ${a.where}`, a.note].filter(Boolean).join(". ") || undefined}>
          {slot && a.id !== a.slot && <span className="mr-2">{a.name}</span>}
          {a.versions.length > 0 ? <span className="font-mono text-[13px]">{versionsOf(a)}</span> : <span className="text-muted">{a.note ? "Definitions only" : "Version not known"}</span>}
        </li>
      ))}
    </ul>
  );
}
