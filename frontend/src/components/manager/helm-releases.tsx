"use client";

import { useQuery } from "@tanstack/react-query";
import { useState } from "react";

import { StatusPill } from "@/components/manager/columns";
import { control, secondaryButton } from "@/components/settings/fields";
import { EmptyState, ErrorState, SkeletonRows } from "@/components/states";
import { Terminal, TimeAgo } from "@/components/ui";
import { api, type HelmRecords, type HelmRelease } from "@/lib/api";
import { chartText, releaseStatus } from "@/lib/helm";

type Selected = { namespace: string | null; name: string };

/** Why some of what Helm knows is missing, in place of a guess. */
export function RecordsNotice({ records, namespace }: { records: HelmRecords; namespace: string | null }) {
  if (records === "read") return null;
  const where = records === "partly" ? "in some of these namespaces" : "in this cluster";
  return (
    <div className="flex flex-col gap-2.5 rounded-lg border border-border bg-surface p-4 text-sm">
      <p className="font-medium">
        {records === "failed" ? "Helm's Records Did Not Load" : "Status and Revisions Are Not Readable Here"}
      </p>
      <p className="max-w-3xl text-muted">
        {records === "failed"
          ? "Status and revisions are unknown until they do. Releases are listed from the objects they installed"
          : `Helm keeps them in Secrets, and KubeiQ has no access to Secrets ${where}. Its read-only access leaves them out on purpose. Releases are listed from the objects they installed. Helm itself shows the rest, with your own access`}
      </p>
      <Terminal commands={[namespace ? `helm list -n ${namespace}` : "helm list -A"]} />
    </div>
  );
}

const cell = "px-2.5 py-2.5 first:pl-4 last:pr-4 sm:px-4 sm:first:pl-5 sm:last:pr-5";

function Row({ release, showNamespace, wide, active, onSelect }: { release: HelmRelease; showNamespace: boolean; wide: string; active: boolean; onSelect: () => void }) {
  const status = releaseStatus(release);
  const chart = chartText(release);
  const unknown = (
    <span className="text-subtle" title="Unknown">
      <span aria-hidden="true">-</span>
      <span className="sr-only">Unknown</span>
    </span>
  );
  return (
    <tr onClick={onSelect} className={`cursor-pointer transition-colors ${active ? "bg-surface-2" : "hover:bg-surface"}`}>
      <td className={`${cell} max-w-64 font-medium`}>
        <button type="button" aria-pressed={active} className="block max-w-full truncate text-left" title={release.name}>
          {release.name}
        </button>
      </td>
      {showNamespace && <td className={`${cell} max-w-48 truncate`}>{release.namespace}</td>}
      <td className={`${cell} whitespace-nowrap`}>
        <StatusPill text={status.label} tone={status.tone} />
      </td>
      <td className={`${cell} text-right tabular-nums`}>{release.revision ?? unknown}</td>
      <td className={`${cell} ${wide} text-right tabular-nums`}>{release.revisions ?? unknown}</td>
      <td className={`${cell} ${wide} max-w-64 truncate`} title={chart || undefined}>
        {chart || unknown}
      </td>
      <td className={`${cell} whitespace-nowrap text-right text-muted`}>{release.changed ? <TimeAgo value={release.changed} /> : unknown}</td>
    </tr>
  );
}

/** Every Helm release of a namespace or of the cluster, the failed and stuck ones first. */
export function HelmReleases({
  cluster,
  namespace,
  selected,
  allNamespaces,
  onSelect,
  onNamespace,
}: {
  cluster: string;
  namespace: string | null;
  selected: Selected | null;
  allNamespaces: boolean;
  onSelect: (selected: Selected) => void;
  onNamespace: (namespace: string) => void;
}) {
  const [filter, setFilter] = useState("");
  const list = useQuery({
    queryKey: ["manager", "helm", cluster, namespace],
    queryFn: () => api.helmReleases(cluster, namespace),
    refetchInterval: 30_000,
  });
  const q = filter.trim().toLowerCase();
  const all = list.data?.releases ?? [];
  const rows = q ? all.filter((r) => r.name.toLowerCase().includes(q)) : all;
  const bad = all.filter((r) => r.advice?.tone === "critical").length;
  const head = "whitespace-nowrap px-2.5 py-2 font-medium first:pl-4 last:pr-4 sm:px-4 sm:first:pl-5 sm:last:pr-5";
  // Beside an open release there is room for the first columns only.
  const wide = selected ? "hidden 2xl:table-cell" : "hidden sm:table-cell";
  return (
    <div className="flex h-full flex-col">
      <div className="flex flex-wrap items-center gap-3 border-b border-border px-4 py-2.5 sm:px-5">
        <h2 className="font-semibold">Helm Releases</h2>
        {list.data && <span className="text-sm tabular-nums text-subtle">{q ? `${rows.length} of ${all.length}` : all.length}</span>}
        {bad > 0 && <span className="text-sm text-danger">{bad} failed or stuck</span>}
        <input
          type="search"
          value={filter}
          onChange={(e) => setFilter(e.target.value)}
          placeholder="Filter by name"
          aria-label="Filter by name"
          className={`${control} ml-auto w-44 sm:w-56`}
        />
      </div>
      <div className="min-h-0 flex-1 overflow-auto">
        {list.error && !list.data && <ErrorState title="The Helm releases did not load" error={list.error} onRetry={() => list.refetch()} />}
        {list.isPending && <SkeletonRows rows={10} className="p-6" />}
        {list.data && list.data.records !== "read" && (
          <div className="p-4 sm:px-5">
            <RecordsNotice records={list.data.records} namespace={namespace} />
          </div>
        )}
        {list.data && rows.length === 0 && (
          <EmptyState
            title={q ? "Nothing Matches" : "No Helm Releases Here"}
            text={
              q
                ? `No release here has "${filter.trim()}" in its name`
                : `Nothing ${namespace ? `in ${namespace}` : "in this cluster"} was installed with Helm, as far as KubeiQ can see. Argo CD installs charts without a release`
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
                <th className={head}>Name</th>
                {!namespace && <th className={head}>Namespace</th>}
                <th className={head}>Status</th>
                <th className={`${head} text-right`}>Revision</th>
                <th className={`${head} ${wide} text-right`} title="How many revisions Helm still keeps">
                  Kept
                </th>
                <th className={`${head} ${wide}`} title="From the helm.sh/chart label on its objects">
                  Chart
                </th>
                <th className={`${head} text-right`}>Last Change</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-border/70">
              {rows.map((r) => (
                <Row
                  key={`${r.namespace}/${r.name}`}
                  release={r}
                  showNamespace={!namespace}
                  wide={wide}
                  active={selected?.name === r.name && selected.namespace === r.namespace}
                  onSelect={() => onSelect({ namespace: r.namespace, name: r.name })}
                />
              ))}
            </tbody>
          </table>
        )}
        {list.data && (list.data.cut.length > 0 || list.data.unchecked.length > 0) && (
          <div className="flex flex-col gap-1 px-4 py-3 text-sm text-warning sm:px-5">
            {list.data.cut.map((text) => (
              <p key={text}>{text}</p>
            ))}
            {list.data.unchecked.length > 0 && <p>Could not read every {list.data.unchecked.join(", ")}, so charts and releases can be missing</p>}
          </div>
        )}
      </div>
    </div>
  );
}
