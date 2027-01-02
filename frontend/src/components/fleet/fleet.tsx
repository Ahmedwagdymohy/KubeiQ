"use client";

import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { useCallback } from "react";

import { FleetCompare } from "@/components/fleet/fleet-compare";
import { FleetInventory } from "@/components/fleet/fleet-inventory";
import { FleetSearch } from "@/components/fleet/fleet-search";
import { primaryButton } from "@/components/settings/fields";
import { useScopedClusters } from "@/components/shell/status-bar";
import { EmptyState, ErrorState, SkeletonRows } from "@/components/states";
import { PageHeader, TabNav } from "@/components/ui";
import { useMe } from "@/hooks/use-me";
import type { FleetView } from "@/lib/fleet-api";

const VIEWS: [FleetView, string][] = [
  ["inventory", "Inventory"],
  ["search", "Search"],
  ["compare", "Compare"],
];

/** Sets or clears parameters of the address, so a view can be shared as a link. */
export type SetParams = (changes: Record<string, string | null>) => void;

/**
 * Every cluster at once: what each one is (Inventory), where an object lives (Search) and how
 * the same namespace differs between two of them (Compare). The view and its inputs are in the
 * address.
 */
export function Fleet() {
  const params = useSearchParams();
  const router = useRouter();
  const admin = useMe().data?.role === "admin";
  const { clusters } = useScopedClusters();
  const wanted = params.get("view");
  const view = VIEWS.find(([id]) => id === wanted)?.[0] ?? "inventory";

  const setParams = useCallback<SetParams>(
    (changes) => {
      const next = new URLSearchParams(window.location.search);
      for (const [key, value] of Object.entries(changes)) {
        if (value) next.set(key, value);
        else next.delete(key);
      }
      router.replace(`/fleet?${next.toString()}`, { scroll: false });
    },
    [router],
  );

  return (
    <div className="flex flex-col gap-5 p-4 sm:p-6">
      <PageHeader title="Fleet" subline="Every cluster of your projects at once" />
      <TabNav label="Fleet views" active={view} items={VIEWS.map(([id, label]) => ({ id, label, href: `/fleet?view=${id}` }))} />

      {/* Inventory and Search ask the server themselves; only Compare needs the list of clusters. */}
      {clusters.data?.length === 0 ? (
        <EmptyState
          title="No Cluster to Show"
          text={admin ? "Connect a cluster and add it to a project. Fleet lists, searches and compares the clusters of your projects" : "Ask an admin to add a cluster to one of your projects"}
          action={
            admin && (
              <Link href="/settings#clusters" className={primaryButton}>
                Connect a Cluster
              </Link>
            )
          }
        />
      ) : view === "inventory" ? (
        <FleetInventory />
      ) : view === "search" ? (
        <FleetSearch params={params} setParams={setParams} />
      ) : clusters.isPending ? (
        <SkeletonRows rows={6} />
      ) : clusters.isError ? (
        <ErrorState title="The clusters did not load" error={clusters.error} onRetry={() => clusters.refetch()} />
      ) : (
        <FleetCompare clusters={clusters.data} params={params} setParams={setParams} />
      )}
    </div>
  );
}
