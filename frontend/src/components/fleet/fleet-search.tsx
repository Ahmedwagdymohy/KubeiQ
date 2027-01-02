"use client";

import { keepPreviousData, useQuery } from "@tanstack/react-query";
import Link from "next/link";
import { useEffect, useState } from "react";

import type { SetParams } from "@/components/fleet/fleet";
import { KindIcon } from "@/components/manager/kind-icons";
import { control } from "@/components/settings/fields";
import { ProductLink } from "@/components/shared/product-link";
import { EmptyState, ErrorState, SkeletonRows } from "@/components/states";
import { TimeAgo } from "@/components/ui";
import { COMPARABLE, fleetApi, fleetHref, objectHref, SEARCH_KINDS, type FleetClusterAnswer, type FleetHit, type FleetQuery } from "@/lib/fleet-api";

const th = "whitespace-nowrap px-3 py-2 text-left font-normal first:pl-4 last:pr-4";
const td = "px-3 py-2 first:pl-4 last:pr-4";
const FIELDS = ["q", "kind", "namespace", "label"] as const;

const keyOf = (q: FleetQuery) => FIELDS.map((f) => q[f]).join("\n");
const sameObject = (a: FleetHit, b: FleetHit) => a.resource === b.resource && a.group === b.group && a.namespace === b.namespace && a.name === b.name;

/**
 * Find an object by name in every cluster of your projects. Kind, namespace and label narrow it.
 * A workload that is in two clusters offers Compare.
 */
export function FleetSearch({ params, setParams }: { params: URLSearchParams; setParams: SetParams }) {
  const inAddress: FleetQuery = { q: params.get("q") ?? "", kind: params.get("kind") ?? "", namespace: params.get("namespace") ?? "", label: params.get("label") ?? "" };
  const address = keyOf(inAddress);
  const [typed, setTyped] = useState(inAddress);
  const [wanted, setWanted] = useState(inAddress);
  const [seen, setSeen] = useState(address);
  // The last few addresses this page wrote itself; they can arrive late while someone types.
  const [written, setWritten] = useState([address]);
  // Any other address (the command palette, a shared link) is a new search: take it over.
  if (address !== seen) {
    setSeen(address);
    if (!written.includes(address)) {
      setTyped(inAddress);
      setWanted(inAddress);
      setWritten([address]);
    }
  }

  // The search follows typing after a pause, and the address follows the search.
  useEffect(() => {
    const timer = setTimeout(() => {
      const next = { q: typed.q.trim(), kind: typed.kind, namespace: typed.namespace.trim(), label: typed.label.trim() };
      setWanted(next);
      setWritten((keys) => [keyOf(next), ...keys].slice(0, 5));
      setParams(Object.fromEntries(FIELDS.map((f) => [f, next[f] || null])));
    }, 300);
    return () => clearTimeout(timer);
  }, [typed, setParams]);

  const ready = wanted.q.length >= 2 || wanted.label.length > 0;
  const found = useQuery({
    queryKey: ["fleet-search", wanted],
    queryFn: ({ signal }) => fleetApi.search(wanted, signal),
    enabled: ready,
    staleTime: 20_000,
    placeholderData: keepPreviousData,
    retry: false,
  });
  const set = (field: keyof FleetQuery) => (e: { target: { value: string } }) => setTyped({ ...typed, [field]: e.target.value });
  const hits = found.data?.hits ?? [];
  const troubled = (found.data?.clusters ?? []).filter((c) => c.state !== "ok");
  const filtered = Boolean(wanted.kind || wanted.namespace || (wanted.q && wanted.label));

  return (
    <div className="flex flex-col gap-4">
      <div className="flex flex-wrap items-center gap-2">
        <input
          type="search"
          autoFocus
          value={typed.q}
          onChange={set("q")}
          placeholder="Name, or part of it"
          aria-label="Name"
          className={`${control} h-9 w-full sm:w-auto sm:min-w-56 sm:max-w-md sm:flex-1`}
        />
        <select aria-label="Kind" value={typed.kind} onChange={set("kind")} className={`${control} h-9 w-full sm:w-48`}>
          <option value="">Any kind</option>
          {SEARCH_KINDS.map((k) => (
            <option key={k} value={k}>
              {k}
            </option>
          ))}
        </select>
        <input value={typed.namespace} onChange={set("namespace")} placeholder="Namespace" aria-label="Namespace" className={`${control} h-9 w-full sm:w-40`} />
        <input value={typed.label} onChange={set("label")} placeholder="Label, as app=web" aria-label="Label" className={`${control} h-9 w-full font-mono sm:w-48 text-[13px] placeholder:font-sans`} />
      </div>

      {!ready ? (
        <EmptyState title="Find an Object in Every Cluster" text="Type at least two letters of its name, or a label. The search reads names live from each cluster, within what your projects let you see" />
      ) : found.isPending ? (
        <SkeletonRows rows={8} />
      ) : found.isError ? (
        <ErrorState title="The search did not work" error={found.error} onRetry={() => found.refetch()} />
      ) : (
        <>
          <Outcome clusters={found.data.clusters} hits={hits.length} truncated={found.data.truncated} searching={found.isFetching} />
          {troubled.length > 0 && (
            <ul role="status" className="flex flex-col gap-1 rounded-lg bg-warning-soft px-4 py-3 text-sm">
              {troubled.map((c) => (
                <li key={c.cluster_id}>
                  <span className="font-mono text-[13px] font-medium">{c.name}</span>{" "}
                  <span className="text-muted">
                    {c.state === "failed" ? "was not searched" : "was searched in part"}: {c.error}
                  </span>
                </li>
              ))}
            </ul>
          )}
          {hits.length === 0 ? (
            <EmptyState title="Nothing Matches" text={`${troubled.length ? "In the clusters that answered, no" : "No"} object ${wanted.q ? "has this name" : "has this label"}${filtered ? " with these filters" : ""}`} />
          ) : (
            <div className="overflow-x-auto rounded-lg border border-border">
              <table className="w-full min-w-[720px] text-sm">
                <thead>
                  <tr className="border-b border-border text-[13px] text-subtle">
                    <th className={th}>Name</th>
                    <th className={th}>Kind</th>
                    <th className={th}>Namespace</th>
                    <th className={th}>Cluster</th>
                    <th className={th}>Created</th>
                    <th className={th}>
                      <span className="sr-only">Actions</span>
                    </th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-border">
                  {hits.map((h) => (
                    <HitRow key={`${h.cluster_id}/${h.group}/${h.resource}/${h.namespace ?? ""}/${h.name}`} hit={h} twin={hits.find((o) => o.cluster_id !== h.cluster_id && sameObject(o, h))} />
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </>
      )}
    </div>
  );
}

function Outcome({ clusters, hits, truncated, searching }: { clusters: FleetClusterAnswer[]; hits: number; truncated: boolean; searching: boolean }) {
  const count = `${hits} ${hits === 1 ? "object" : "objects"}`;
  return (
    <p className="flex items-center gap-2 text-sm text-muted" aria-live="polite">
      {truncated ? `The first ${count}. Narrow the search to see the rest` : `${count} in ${clusters.length} ${clusters.length === 1 ? "cluster" : "clusters"}`}
      {searching && <span role="status" aria-label="Searching" className="h-2 w-2 animate-pulse rounded-full bg-accent" />}
    </p>
  );
}

function HitRow({ hit: h, twin }: { hit: FleetHit; twin?: FleetHit }) {
  return (
    <tr className="hover:bg-surface">
      <td className={td}>
        <span className="flex items-center gap-2">
          <KindIcon resource={h.resource} className="shrink-0 text-subtle" />
          <ProductLink href={objectHref(h.cluster_id, h)} plain="break-all font-mono text-[13px]" className="break-all font-mono text-[13px] hover:underline">
            {h.name}
          </ProductLink>
        </span>
      </td>
      <td className={`${td} whitespace-nowrap text-muted`}>{h.kind}</td>
      <td className={`${td} font-mono text-[13px] text-muted`}>{h.namespace ?? <span className="font-sans text-subtle">Cluster-wide</span>}</td>
      <td className={`${td} whitespace-nowrap font-mono text-[13px]`}>{h.cluster_name}</td>
      <td className={`${td} whitespace-nowrap text-muted`}>
        <TimeAgo value={h.created} />
      </td>
      <td className={`${td} whitespace-nowrap text-right`}>
        {twin && h.namespace && COMPARABLE.has(h.kind) && (
          <Link
            href={fleetHref("compare", { left: h.cluster_id, right: twin.cluster_id, namespace: h.namespace, kind: h.kind, name: h.name })}
            className="text-sm font-medium text-accent hover:underline"
            title={`Compare with ${twin.cluster_name}`}
          >
            Compare
          </Link>
        )}
      </td>
    </tr>
  );
}
