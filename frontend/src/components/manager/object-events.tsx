"use client";

import { useQuery } from "@tanstack/react-query";

import { EmptyState, ErrorState, SkeletonRows } from "@/components/states";
import { Dot, TimeAgo } from "@/components/ui";
import { api } from "@/lib/api";

export function ObjectEvents({
  cluster,
  kind,
  namespace,
  name,
}: {
  cluster: string;
  kind: string;
  namespace: string | null;
  name: string;
}) {
  const events = useQuery({
    queryKey: ["manager", "events", cluster, kind, namespace, name],
    queryFn: () => api.events(cluster, kind, namespace, name),
    refetchInterval: 15_000,
  });
  if (events.error && !events.data) return <ErrorState title="The events did not load" error={events.error} onRetry={() => events.refetch()} />;
  if (events.isPending) return <SkeletonRows rows={5} className="p-6" />;
  if (events.data.length === 0) return <EmptyState title="No Recent Events" text="Kubernetes keeps events for about an hour. Nothing has happened to this object since" />;
  return (
    <ul className="flex flex-col divide-y divide-border">
      {events.data.map((e, i) => (
        <li key={i} className="flex flex-col gap-1 px-6 py-3 text-sm">
          <span className="flex items-center gap-2">
            <Dot tone={e.type === "Warning" ? "warning" : "info"} />
            <span className="font-medium">{e.reason}</span>
            <span className="ml-auto text-xs text-subtle">
              {e.count > 1 ? `${e.count}x · ` : ""}
              <TimeAgo value={e.last_seen} />
            </span>
          </span>
          <span className="break-words text-muted">{e.message}</span>
        </li>
      ))}
    </ul>
  );
}
