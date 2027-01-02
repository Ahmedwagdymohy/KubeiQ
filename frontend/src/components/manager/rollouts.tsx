"use client";

import { useQuery } from "@tanstack/react-query";
import Link from "next/link";
import { useState } from "react";

import { StatusPill } from "@/components/manager/columns";
import { ProductLink } from "@/components/shared/product-link";
import { control, secondaryButton } from "@/components/settings/fields";
import { EmptyState, ErrorState, SkeletonRows } from "@/components/states";
import { Preview, TimeAgo } from "@/components/ui";
import { investigateHref, managerHref } from "@/lib/fleet";
import { pullMark } from "@/lib/git";
import { rolloutsApi, VERDICT, type Rollout } from "@/lib/rollouts";

const RANK: Record<Rollout["verdict"], number> = { regressed: 0, watching: 1, inconclusive: 2, healthy: 3 };

export function useRollouts(cluster: string, namespace: string | null, workload?: string, enabled = true) {
  return useQuery({
    queryKey: ["rollouts", cluster, namespace, workload ?? null],
    queryFn: () => rolloutsApi.list(cluster, namespace, workload),
    refetchInterval: 30_000,
    enabled,
    retry: false,
  });
}

/** Where a rollout came from: the commit and pull request when Git delivered it, else the tool. */
export function RolloutSource({ rollout }: { rollout: Rollout }) {
  const source = rollout.source;
  if (!source?.commit) return rollout.via ? <span>{rollout.via}</span> : <span className="text-subtle">Unknown</span>;
  const short = source.commit.slice(0, 7);
  return (
    <span className="flex min-w-0 flex-wrap items-baseline gap-x-1.5">
      <span className="whitespace-nowrap">{source.tool}</span>
      {source.commit_url ? (
        <a href={source.commit_url} target="_blank" rel="noreferrer" className="font-mono text-[13px] text-accent hover:underline" onClick={(e) => e.stopPropagation()}>
          {short}
        </a>
      ) : (
        <span className="font-mono text-[13px]">{short}</span>
      )}
      {source.pull_url && source.pull_number && (
        <a href={source.pull_url} target="_blank" rel="noreferrer" className="whitespace-nowrap text-accent hover:underline" onClick={(e) => e.stopPropagation()}>
          {pullMark(source.pull_url.includes("merge_requests") ? "gitlab" : "github")}
          {source.pull_number}
        </a>
      )}
    </span>
  );
}

const cell = "px-2.5 py-2.5 align-top first:pl-4 last:pr-4 sm:px-4 sm:first:pl-5 sm:last:pr-5";

function Row({ cluster, rollout }: { cluster: string; rollout: Rollout }) {
  const [kind, namespace, name] = rollout.workload.split("/");
  const verdict = VERDICT[rollout.verdict];
  return (
    <tr className="hover:bg-surface">
      <td className={`${cell} max-w-64`}>
        <Link href={managerHref(cluster, { kind, namespace, name })} className="block truncate font-medium hover:underline" title={name}>
          {name}
        </Link>
        <span className="block truncate text-[13px] text-subtle">
          {kind} in {namespace}
        </span>
      </td>
      <td className={`${cell} whitespace-nowrap`}>
        <StatusPill text={verdict.label} tone={verdict.tone} />
      </td>
      <td className={`${cell} min-w-56 max-w-xl`}>
        <span className="block break-words">{rollout.title}</span>
        {rollout.detail && <span className="block break-words text-[13px] text-muted">{rollout.detail}</span>}
        {rollout.verdict === "watching" && <span className="block text-[13px] text-subtle">Decided after it stays quiet for ten minutes</span>}
        {rollout.verdict === "regressed" && (
          <ProductLink href={investigateHref(cluster, { namespace, ref: rollout.workload })} className="text-[13px] text-accent hover:underline">
            Investigate
          </ProductLink>
        )}
      </td>
      <td className={`${cell} hidden text-muted lg:table-cell`}>
        <RolloutSource rollout={rollout} />
        {rollout.source?.commit_title && (
          <span className="block max-w-72 truncate text-[13px] text-subtle" title={rollout.source.commit_title}>
            {rollout.source.commit_title}
          </span>
        )}
      </td>
      <td className={`${cell} whitespace-nowrap text-right text-muted`}>
        <TimeAgo value={rollout.at} />
      </td>
    </tr>
  );
}

/** The rollouts Watch saw in a cluster and what became of each, the regressed ones first. */
export function Rollouts({
  cluster,
  namespace,
  allNamespaces,
  onNamespace,
}: {
  cluster: string;
  namespace: string | null;
  allNamespaces: boolean;
  onNamespace: (namespace: string) => void;
}) {
  const [filter, setFilter] = useState("");
  const list = useRollouts(cluster, namespace);
  const q = filter.trim().toLowerCase();
  const all = [...(list.data ?? [])].sort((a, b) => RANK[a.verdict] - RANK[b.verdict] || b.at.localeCompare(a.at));
  const rows = q ? all.filter((r) => r.workload.toLowerCase().includes(q) || r.title.toLowerCase().includes(q)) : all;
  const regressed = all.filter((r) => r.verdict === "regressed").length;
  const head = "whitespace-nowrap px-2.5 py-2 font-medium first:pl-4 last:pr-4 sm:px-4 sm:first:pl-5 sm:last:pr-5";
  return (
    <div className="flex h-full flex-col">
      <div className="flex flex-wrap items-center gap-3 border-b border-border px-4 py-2.5 sm:px-5">
        <h2 className="font-semibold">Rollouts</h2>
        <Preview untried="over days on a busy cluster" />
        {list.data && <span className="text-sm tabular-nums text-subtle">{q ? `${rows.length} of ${all.length}` : all.length}</span>}
        {regressed > 0 && <span className="text-sm text-danger">{regressed} regressed</span>}
        <input
          type="search"
          value={filter}
          onChange={(e) => setFilter(e.target.value)}
          placeholder="Filter by workload or change"
          aria-label="Filter by workload or change"
          className={`${control} ml-auto w-48 sm:w-64`}
        />
      </div>
      <div className="min-h-0 flex-1 overflow-auto">
        {list.error && !list.data && <ErrorState title="The rollouts did not load" error={list.error} onRetry={() => list.refetch()} />}
        {list.isPending && <SkeletonRows rows={10} className="p-6" />}
        {list.data && rows.length === 0 && (
          <EmptyState
            title={q ? "Nothing Matches" : "No Rollouts Yet"}
            text={
              q
                ? `No rollout here has "${filter.trim()}" in its workload or change`
                : `When a Deployment, StatefulSet or DaemonSet ${namespace ? `in ${namespace} ` : ""}gets a new version, Watch checks whether it stays healthy and the verdict shows here. Rollouts of the last 30 days are kept`
            }
            action={
              !q && namespace && allNamespaces ? (
                <button type="button" className={secondaryButton} onClick={() => onNamespace("")}>
                  Show All Namespaces
                </button>
              ) : undefined
            }
          />
        )}
        {rows.length > 0 && (
          <table className="w-full text-left text-sm">
            <thead className="sticky top-0 z-10 border-b border-border bg-bg text-xs text-subtle">
              <tr>
                <th className={head}>Workload</th>
                <th className={head} title="Whether the workload stayed healthy after the rollout">
                  Verdict
                </th>
                <th className={head}>What Changed</th>
                <th className={`${head} hidden lg:table-cell`}>Delivered By</th>
                <th className={`${head} text-right`}>Rolled Out</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-border/70">
              {rows.map((r) => (
                <Row key={r.id} cluster={cluster} rollout={r} />
              ))}
            </tbody>
          </table>
        )}
      </div>
    </div>
  );
}
