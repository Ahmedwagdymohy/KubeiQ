"use client";

import { useInfiniteQuery } from "@tanstack/react-query";

import { useState } from "react";

import { EmptyState, ErrorState, SkeletonRows } from "@/components/states";
import { Dot, SectionLabel, TimeAgo } from "@/components/ui";
import { useClusterName } from "@/hooks/use-cluster-name";
import { api, type InvestigationSummary } from "@/lib/api";

/** Investigations shown at first and loaded by each Show More. */
const PAGE_SIZE = 10;

// Other screens still import the relative time from here; the one helper lives in lib/time.
export { timeAgo } from "@/lib/time";

export function tone(item: InvestigationSummary): string {
  if (item.status === "failed") return "critical";
  if (item.status !== "completed") return "healthy";
  if (item.healthy) return "healthy";
  return item.severity ?? "warning";
}

export function headline(item: InvestigationSummary): string {
  if (item.status === "failed") return "Investigation failed";
  if (item.status !== "completed") return "Investigating";
  if (item.healthy) return "No issues found";
  if (item.incident_count === 0) return "Not fully checked";
  return `${item.incident_count} issue${item.incident_count === 1 ? "" : "s"} found`;
}

/** The word a screen reader hears for the row's dot. */
function toneLabel(item: InvestigationSummary): string {
  if (item.status === "failed") return "Failed";
  if (item.status !== "completed") return "Running";
  if (item.healthy) return "Healthy";
  if (item.incident_count === 0) return "Not fully checked";
  return item.severity === "critical" ? "Critical" : item.severity === "info" ? "Info" : "Warning";
}

export function HistoryList({
  activeId,
  loadingId = null,
  cluster,
  onOpen,
}: {
  activeId: string | null;
  /** The investigation being opened, shown as busy until it is on screen. */
  loadingId?: string | null;
  /** The cluster in scope; the list starts on its investigations. */
  cluster: string | null;
  onOpen: (id: string) => void;
}) {
  const nameOf = useClusterName();
  const [everywhere, setEverywhere] = useState(false);
  const scoped = cluster && !everywhere ? cluster : null;
  const history = useInfiniteQuery({
    queryKey: ["investigations", "history", scoped],
    queryFn: ({ pageParam }) => api.investigationHistory(scoped, PAGE_SIZE, pageParam),
    initialPageParam: undefined as string | undefined,
    // A full page means there may be more; the next page starts before its last item.
    getNextPageParam: (last) => (last.length === PAGE_SIZE ? last.at(-1)?.created_at : undefined),
  });
  const items = history.data?.pages.flat();

  return (
    <section className="flex flex-col gap-3 bg-bg p-6">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <SectionLabel>Recent Investigations</SectionLabel>
        {cluster && (
          <div role="group" aria-label="Show investigations of" className="flex rounded-lg border border-border p-0.5 text-sm">
            {[
              { label: "This Cluster", value: false },
              { label: "All Clusters", value: true },
            ].map((option) => (
              <button
                key={option.label}
                type="button"
                aria-pressed={everywhere === option.value}
                onClick={() => setEverywhere(option.value)}
                className={`rounded-md px-2 py-0.5 transition-colors ${
                  everywhere === option.value ? "bg-surface-2 font-medium text-fg" : "text-muted hover:text-fg"
                }`}
              >
                {option.label}
              </button>
            ))}
          </div>
        )}
      </div>

      {history.isPending ? (
        <SkeletonRows rows={6} className="py-2" />
      ) : history.error && !items ? (
        <ErrorState title="Investigations did not load" error={history.error} onRetry={() => history.refetch()} className="py-8" />
      ) : items?.length === 0 ? (
        <EmptyState
          className="py-8"
          title="No Investigations Yet"
          text={scoped ? `Nothing has been scanned on ${nameOf(scoped)} yet. Pick a namespace above and investigate` : "Pick a namespace above and investigate; every scan is kept here"}
          action={
            scoped && (
              <button type="button" onClick={() => setEverywhere(true)} className="text-sm font-medium text-accent hover:underline">
                Show All Clusters
              </button>
            )
          }
        />
      ) : (
        <ul className="-mx-2 flex flex-col gap-0.5">
          {items?.map((item) => (
            <li key={item.id}>
              <button
                type="button"
                onClick={() => onOpen(item.id)}
                aria-current={item.id === activeId ? "true" : undefined}
                aria-busy={item.id === loadingId}
                className={`flex w-full items-start gap-3 rounded-lg px-2 py-2.5 text-left transition-colors hover:bg-surface ${
                  item.id === activeId ? "bg-surface-2" : ""
                } ${item.id === loadingId ? "animate-pulse" : ""}`}
              >
                <span className="pt-1.5">
                  <Dot tone={tone(item)} label={toneLabel(item)} pulse={item.status === "running" || item.status === "queued"} />
                </span>
                <span className="flex min-w-0 flex-col gap-0.5">
                  <span className="text-sm font-medium text-fg">
                    {headline(item)}
                    <span className="font-normal text-subtle">
                      {" "}
                      · <TimeAgo value={item.created_at} />
                    </span>
                  </span>
                  <span className="truncate text-sm text-muted">
                    {item.namespace ? <span className="font-mono text-xs">{item.namespace}</span> : "All namespaces"}
                    {!scoped && <> on {nameOf(item.cluster_id)}</>}
                    {item.from_alert && " · from an alert"}
                  </span>
                  {item.status === "completed" && !item.healthy && item.summary && (
                    <span className="line-clamp-2 text-sm text-subtle">{item.summary}</span>
                  )}
                  {item.status === "failed" && item.error && (
                    <span className="line-clamp-2 text-sm text-danger/80">{item.error}</span>
                  )}
                </span>
              </button>
            </li>
          ))}
        </ul>
      )}
      {history.isFetchNextPageError && (
        <p role="alert" className="text-sm text-danger">
          Older investigations did not load
        </p>
      )}
      {history.hasNextPage && (
        <button
          type="button"
          onClick={() => history.fetchNextPage()}
          disabled={history.isFetchingNextPage}
          className="self-start text-sm font-medium text-muted transition-colors hover:text-fg disabled:opacity-60"
        >
          {history.isFetchingNextPage ? "Loading" : history.isFetchNextPageError ? "Try Again" : "Show More"}
        </button>
      )}
    </section>
  );
}
