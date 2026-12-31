"use client";

import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { useState } from "react";

import type { SetParams } from "@/components/fleet/fleet";
import { CloseIcon } from "@/components/icons";
import { KindIcon } from "@/components/manager/kind-icons";
import { control } from "@/components/settings/fields";
import { NamespacePicker } from "@/components/shared/namespace-picker";
import { ProductLink } from "@/components/shared/product-link";
import { EmptyState, ErrorState, SkeletonRows } from "@/components/states";
import { useAccess } from "@/hooks/use-access";
import { api, type Cluster } from "@/lib/api";
import { fleetApi, type CompareQuery, type Comparison, type Difference, type ObjectDiff } from "@/lib/fleet-api";
import { managerHref } from "@/lib/fleet";

/** Cluster Manager's icon for a kind is named after its resource. */
const RESOURCE: Record<string, string> = {
  Deployment: "deployments",
  StatefulSet: "statefulsets",
  DaemonSet: "daemonsets",
  CronJob: "cronjobs",
  ConfigMap: "configmaps",
  Secret: "secrets",
  Service: "services",
  Ingress: "ingresses",
  HorizontalPodAutoscaler: "horizontalpodautoscalers",
};

function useNamespaces(cluster: string) {
  return useQuery({ queryKey: ["namespaces", cluster], queryFn: () => api.namespaces(cluster), enabled: Boolean(cluster) });
}

/**
 * The same namespace in two clusters, object by object: what differs, what only one side has.
 * With a workload in the address, only that workload and the ConfigMaps and Secrets it reads.
 */
export function FleetCompare({ clusters, params, setParams }: { clusters: Cluster[]; params: URLSearchParams; setParams: SetParams }) {
  const known = (id: string | null) => (id && clusters.some((c) => c.id === id) ? id : "");
  const left = known(params.get("left")) || clusters[0]?.id || "";
  const right = known(params.get("right")) || clusters.find((c) => c.id !== left)?.id || left;
  const namespace = params.get("namespace") ?? "";
  const rightNamespace = params.get("right_namespace") ?? "";
  const kind = params.get("kind") ?? "";
  const name = params.get("name") ?? "";
  const [identical, setIdentical] = useState(false);
  const { can } = useAccess();
  const leftNamespaces = useNamespaces(left);
  const rightNamespaces = useNamespaces(right);

  const wanted: CompareQuery = { left, right, namespace, rightNamespace: rightNamespace === namespace ? "" : rightNamespace, kind, name };
  const sameSides = left === right && (rightNamespace || namespace) === namespace;
  const ready = Boolean(left && right && namespace) && !sameSides;
  const compared = useQuery({
    queryKey: ["fleet-compare", wanted],
    queryFn: ({ signal }) => fleetApi.compare(wanted, signal),
    enabled: ready,
    placeholderData: keepPreviousData,
    retry: false,
  });
  const nameOf = (id: string) => clusters.find((c) => c.id === id)?.name ?? id;
  const option = (c: Cluster) => (
    <option key={c.id} value={c.id}>
      {c.name}
    </option>
  );

  return (
    <div className="flex flex-col gap-5">
      <div className="flex flex-wrap items-end gap-x-4 gap-y-3">
        <Choice label="Compare">
          <select aria-label="First cluster" value={left} onChange={(e) => setParams({ left: e.target.value, right, namespace: null, right_namespace: null, kind: null, name: null })} className={`${control} h-9 w-full max-w-full font-mono text-[13px] sm:w-auto`}>
            {clusters.map(option)}
          </select>
        </Choice>
        <Choice label="With">
          <select aria-label="Second cluster" value={right} onChange={(e) => setParams({ left, right: e.target.value, right_namespace: null })} className={`${control} h-9 w-full max-w-full font-mono text-[13px] sm:w-auto`}>
            {clusters.map(option)}
          </select>
        </Choice>
        <Choice label="Namespace">
          <NamespacePicker
            value={namespace}
            namespaces={leftNamespaces.data ?? []}
            allowAll={false}
            allLabel="Pick a namespace"
            loading={leftNamespaces.isPending}
            onChange={(ns) => setParams({ left, right, namespace: ns, kind: null, name: null })}
            className="h-9 w-full sm:w-52"
          />
        </Choice>
        <Choice label={`In ${nameOf(right)}`}>
          <NamespacePicker
            value={rightNamespace === namespace ? "" : rightNamespace}
            namespaces={(rightNamespaces.data ?? []).filter((ns) => ns !== namespace)}
            allowAll
            allLabel="The same namespace"
            label={`Namespace in ${nameOf(right)}`}
            loading={rightNamespaces.isPending}
            onChange={(ns) => setParams({ left, right, right_namespace: ns || null })}
            className="h-9 w-full sm:w-52"
          />
        </Choice>
      </div>

      {kind && name && (
        <p className="flex items-center gap-2 text-sm">
          <span className="text-muted">Only</span>
          <span className="flex items-center gap-1.5 rounded-md bg-surface-2 py-0.5 pl-2 pr-1 font-mono text-[13px]">
            {kind}/{name}
            <button type="button" onClick={() => setParams({ kind: null, name: null })} aria-label="Compare the whole namespace" title="Compare the whole namespace" className="rounded p-0.5 text-subtle hover:text-fg">
              <CloseIcon width={12} height={12} />
            </button>
          </span>
          <span className="text-muted">and the ConfigMaps and Secrets it reads</span>
        </p>
      )}

      {sameSides && namespace ? (
        <EmptyState title="Both Sides Are the Same" text="Pick a second cluster, or another namespace on the right" />
      ) : !namespace ? (
        <EmptyState
          title="Pick a Namespace to Compare"
          text={`KubeiQ reads it in ${nameOf(left)} and ${nameOf(right)} and lists what differs: images, replicas, resources, environment, ConfigMap keys and what only one side has`}
        />
      ) : compared.isPending ? (
        <SkeletonRows rows={8} />
      ) : compared.isError ? (
        <ErrorState title="The comparison did not work" error={compared.error} onRetry={() => compared.refetch()} />
      ) : (
        <Result
          data={compared.data}
          identical={identical}
          onIdentical={setIdentical}
          stale={compared.isPlaceholderData}
          link={(side, o) => {
            const at = side === "left" ? compared.data.left : compared.data.right;
            return can("read", at.cluster_id, at.namespace) ? managerHref(at.cluster_id, { kind: o.kind, namespace: at.namespace, name: o.name }) : null;
          }}
        />
      )}
    </div>
  );
}

function Choice({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div className="flex w-full min-w-0 flex-col gap-1 sm:w-auto sm:max-w-56">
      <span className="truncate text-[13px] text-subtle">{label}</span>
      {children}
    </div>
  );
}

const plural = (n: number, one: string, many: string) => `${n} ${n === 1 ? one : many}`;

function Result({
  data,
  identical,
  onIdentical,
  stale,
  link,
}: {
  data: Comparison;
  identical: boolean;
  onIdentical: (show: boolean) => void;
  stale: boolean;
  link: (side: "left" | "right", o: ObjectDiff) => string | null;
}) {
  const shown = data.objects.filter((o) => identical || o.state !== "same");
  const total = data.objects.length;
  const summary = [
    data.different && plural(data.different, "object differs", "objects differ"),
    data.only_left && `${data.only_left} only in ${data.left.cluster_name}`,
    data.only_right && `${data.only_right} only in ${data.right.cluster_name}`,
    data.same && `${data.same} the same`,
  ].filter(Boolean);

  return (
    <div className={`flex flex-col gap-4 transition-opacity ${stale ? "opacity-60" : ""}`}>
      <div className="flex flex-wrap items-center gap-x-4 gap-y-2">
        <p className="mr-auto text-sm" aria-live="polite">
          {total === 0 ? <span className="text-muted">Nothing to compare</span> : summary.join(", ")}
        </p>
        {data.same > 0 && (
          <label className="flex items-center gap-2 text-sm text-muted">
            <input type="checkbox" checked={identical} onChange={(e) => onIdentical(e.target.checked)} className="h-4 w-4 accent-[var(--accent)]" />
            Show what is the same
          </label>
        )}
      </div>

      {data.notes.length > 0 && (
        <ul className="flex flex-col gap-1 rounded-lg bg-warning-soft px-4 py-3 text-sm text-muted">
          {data.notes.map((n) => (
            <li key={n}>{n}</li>
          ))}
        </ul>
      )}

      {total === 0 ? (
        <EmptyState title="Neither Side Has It" text={`Nothing that KubeiQ compares was found in ${data.left.namespace} of ${data.left.cluster_name} or in ${data.right.namespace} of ${data.right.cluster_name}`} />
      ) : shown.length === 0 ? (
        <EmptyState title="No Differences" text={`${plural(data.same, "object is", "objects are")} set up the same way on both sides`} />
      ) : (
        <ul className="flex flex-col gap-3">
          {shown.map((o) => (
            <ObjectCard key={`${o.kind}/${o.name}`} object={o} data={data} href={link(o.state === "only_right" ? "right" : "left", o)} />
          ))}
        </ul>
      )}
    </div>
  );
}

function ObjectCard({ object: o, data, href }: { object: ObjectDiff; data: Comparison; href: string | null }) {
  const state =
    o.state === "different"
      ? null
      : o.state === "same"
        ? { text: "The same", tone: "text-subtle" }
        : { text: `Only in ${o.state === "only_left" ? data.left.cluster_name : data.right.cluster_name}`, tone: "text-warning" };
  return (
    <li className="overflow-hidden rounded-lg border border-border">
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1 px-4 py-2.5">
        <KindIcon resource={RESOURCE[o.kind] ?? o.kind.toLowerCase()} className="shrink-0 text-subtle" />
        <ProductLink href={href} plain="break-all font-mono text-[13px] font-medium" className="break-all font-mono text-[13px] font-medium hover:underline">
          {o.name}
        </ProductLink>
        <span className="text-sm text-muted">{o.kind}</span>
        {state ? <span className={`ml-auto text-sm ${state.tone}`}>{state.text}</span> : <span className="ml-auto text-sm text-muted">{plural(o.differences.length + o.more, "difference", "differences")}</span>}
      </div>
      {o.differences.length > 0 && (
        <div className="overflow-x-auto border-t border-border">
          <table className="w-full table-fixed sm:min-w-[640px] text-sm">
            <thead>
              <tr className="text-[13px] text-subtle">
                <th className="w-[30%] px-4 py-1.5 text-left font-normal">Setting</th>
                <th className="break-words px-3 py-1.5 text-left font-mono font-normal">{data.left.cluster_name}</th>
                <th className="break-words px-3 py-1.5 pr-4 text-left font-mono font-normal">{data.right.cluster_name}</th>
              </tr>
            </thead>
            <tbody>
              {o.differences.map((d) => (
                <tr key={`${d.area}/${d.what}`} className="border-t border-border/70 align-top">
                  <th scope="row" className="break-words px-4 py-2 text-left font-normal">
                    {d.what}
                  </th>
                  <Value difference={d} side="left" />
                  <Value difference={d} side="right" />
                </tr>
              ))}
            </tbody>
          </table>
          {o.more > 0 && <p className="border-t border-border/70 px-4 py-2 text-[13px] text-subtle">And {o.more} more</p>}
        </div>
      )}
    </li>
  );
}

function Value({ difference: d, side }: { difference: Difference; side: "left" | "right" }) {
  const value = side === "left" ? d.left : d.right;
  const cell = `px-3 py-2 ${side === "right" ? "pr-4" : ""}`;
  if (d.only && d.only !== side) return <td className={`${cell} text-subtle`}>Not set</td>;
  if (value !== null) return <td className={`${cell} break-all font-mono text-[13px]`}>{value}</td>;
  // Set here, and not shown: it may be secret, or is too long to read in a table.
  return <td className={`${cell} text-muted`}>{d.only ? (d.hidden ? "Set, value hidden" : "Set") : d.hidden ? "Differs, value hidden" : "Differs"}</td>;
}
