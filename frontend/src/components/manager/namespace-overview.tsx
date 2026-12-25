"use client";

import { useQuery } from "@tanstack/react-query";
import Link from "next/link";
import type { ReactNode } from "react";

import { age } from "@/components/manager/kinds";
import { secondaryButton } from "@/components/settings/fields";
import { ProductLink } from "@/components/shared/product-link";
import { EmptyState, ErrorState, SkeletonRows } from "@/components/states";
import { Dot, TimeAgo } from "@/components/ui";
import { useAccess } from "@/hooks/use-access";
import { healthLabel, useClusterHealth } from "@/hooks/use-cluster-health";
import { api, type LimitRule, type Measure, type QuotaItem, type WorkloadHealth } from "@/lib/api";
import { byNamespace, byUrgency, investigateHref, managerHref } from "@/lib/fleet";
import { bytes, cores, USAGE_BAR, usageTone } from "@/lib/usage";

/** The kinds people open next, by Cluster Manager key. */
const KINDS: [string, string][] = [
  ["core/v1/pods", "Pods"],
  ["apps/v1/deployments", "Deployments"],
  ["core/v1/services", "Services"],
  ["core/v1/configmaps", "ConfigMaps"],
  ["core/v1/persistentvolumeclaims", "Volume Claims"],
];
const MAX_WORKLOADS = 20;
const WARNINGS = 8;

const plural = (n: number, one: string, many = `${one}s`) => `${n} ${n === 1 ? one : many}`;

function Section({ title, action, children }: { title: string; action?: ReactNode; children: ReactNode }) {
  return (
    <section className="flex flex-col gap-3">
      <div className="flex items-baseline justify-between gap-3">
        <h3 className="text-sm font-medium text-muted">{title}</h3>
        {action}
      </div>
      {children}
    </section>
  );
}

function Bar({ value, label }: { value: number; label: string }) {
  return (
    <span role="img" aria-label={`${label}: ${Math.round(value)}%`} className="block h-1.5 overflow-hidden rounded-full bg-surface-2">
      <span className={`block h-full rounded-full ${USAGE_BAR[usageTone(value)]}`} style={{ width: `${Math.min(100, value)}%` }} />
    </span>
  );
}

/** Usage against the limits, or against the requests while some containers have no limit. */
function Usage({ label, measure, show }: { label: string; measure: Measure; show: (n: number) => string }) {
  const { used, requested, limit, unlimited } = measure;
  const ceiling = !unlimited && limit > 0;
  const against = ceiling ? limit : requested;
  return (
    <div className="flex flex-col gap-2 rounded-lg border border-border p-4">
      <div className="flex items-baseline justify-between gap-3 text-sm">
        <span className="font-medium">{label}</span>
        <span className="tabular-nums text-muted">
          {used === null ? "Usage unknown" : `${show(used)} used${against > 0 ? ` of ${show(against)} ${ceiling ? "limit" : "requested"}` : ""}`}
        </span>
      </div>
      {used !== null && against > 0 && <Bar value={(100 * used) / against} label={label} />}
      <p className="text-sm text-subtle">
        {requested > 0 ? `${show(requested)} requested` : "Nothing requested"}, {limit > 0 ? `${show(limit)} limit` : "no limit"}
        {unlimited > 0 && limit > 0 && `. ${plural(unlimited, "container has", "containers have")} no limit`}
      </p>
    </div>
  );
}

function QuotaRow({ item }: { item: QuotaItem }) {
  const show = item.unit === "cores" ? cores : item.unit === "bytes" ? bytes : (n: number) => n.toLocaleString();
  // A quota of 0 allows nothing, so it is full from the start.
  const value = item.hard > 0 ? (100 * item.used) / item.hard : 100;
  return (
    <li className="flex flex-col gap-1.5 px-4 py-2.5 text-sm">
      <span className="flex flex-wrap items-baseline justify-between gap-x-3">
        <span className="break-all font-mono text-[13px]">{item.resource}</span>
        <span className="tabular-nums text-muted">
          {show(item.used)} of {show(item.hard)}
          {value >= 100 && <span className="text-danger"> · full</span>}
        </span>
      </span>
      <Bar value={value} label={item.resource} />
    </li>
  );
}

function limitText(rule: LimitRule): string {
  return [
    rule.default_request && `requests ${rule.default_request} by default`,
    rule.default && `limit ${rule.default} by default`,
    rule.min && `at least ${rule.min}`,
    rule.max && `at most ${rule.max}`,
  ]
    .filter(Boolean)
    .join(", ");
}

function Health({ cluster, health }: { cluster: string; health: WorkloadHealth }) {
  const { can } = useAccess();
  const bad = byUrgency(health.unhealthy);
  return (
    <>
      <p className="flex flex-wrap items-center gap-x-4 gap-y-1 text-sm">
        {(
          [
            ["critical", health.failing, "failing"],
            ["warning", health.degraded, "degraded"],
            ["healthy", health.healthy, "healthy"],
          ] as const
        ).map(([tone, count, word]) => (
          <span key={word} className={`flex items-center gap-2 tabular-nums ${count ? "text-fg" : "text-subtle"}`}>
            <Dot tone={count ? tone : "none"} label={word} />
            {count} {word}
          </span>
        ))}
        <span className="text-subtle">{plural(health.total, "workload")}</span>
      </p>
      {health.gaps.length > 0 && <p className="text-sm text-warning">Some objects could not be read, so problems may be missing here</p>}
      {bad.length > 0 && (
        <ul className="flex flex-col divide-y divide-border rounded-lg border border-border">
          {bad.slice(0, MAX_WORKLOADS).map((w) => (
            <li key={w.ref} className="flex items-start gap-3 px-4 py-2.5 text-sm">
              <span className="flex h-5 items-center">
                <Dot tone={w.status === "failing" ? "critical" : "warning"} label={w.status} />
              </span>
              <div className="flex min-w-0 flex-1 flex-col">
                <Link href={managerHref(cluster, w)} className="break-all font-medium hover:underline">
                  {w.name}
                </Link>
                <span className="break-words text-muted">
                  {w.kind} · {w.reason}
                </span>
              </div>
              {can("investigate", cluster, w.namespace) && (
                <ProductLink href={investigateHref(cluster, w)} className="shrink-0 text-accent hover:underline">
                  Investigate
                </ProductLink>
              )}
            </li>
          ))}
          {bad.length > MAX_WORKLOADS && <li className="px-4 py-2.5 text-sm text-subtle">and {bad.length - MAX_WORKLOADS} more</li>}
        </ul>
      )}
    </>
  );
}

function Warnings({ cluster, namespace }: { cluster: string; namespace: string }) {
  const events = useQuery({
    queryKey: ["feed", cluster, namespace, "warnings", WARNINGS],
    queryFn: () => api.feed(cluster, { namespace, warnings: true, limit: WARNINGS }),
    refetchInterval: 30_000,
  });
  if (events.isPending) return <SkeletonRows rows={3} />;
  if (events.error) return <ErrorState title="The warnings did not load" error={events.error} onRetry={() => events.refetch()} />;
  if (events.data.length === 0) return <p className="text-sm text-muted">No recent warnings</p>;
  return (
    <ul className="flex flex-col divide-y divide-border rounded-lg border border-border">
      {events.data.map((e, i) => (
        <li key={i} className="flex flex-col gap-0.5 px-4 py-2.5 text-sm">
          <span className="flex items-baseline justify-between gap-3">
            <span className="min-w-0">
              <span className="font-medium text-warning">{e.reason}</span>{" "}
              <span className="break-all font-mono text-[13px]">{e.name}</span>
              {e.count > 1 && <span className="text-subtle"> ×{e.count}</span>}
            </span>
            <TimeAgo value={e.last_seen} className="shrink-0 text-subtle" />
          </span>
          <span className="line-clamp-2 break-words text-muted">{e.message}</span>
        </li>
      ))}
    </ul>
  );
}

function OneNamespace({ cluster, namespace, onKind }: { cluster: string; namespace: string; onKind: (key: string) => void }) {
  const health = useClusterHealth(cluster, namespace);
  const { can } = useAccess();
  const overview = useQuery({
    queryKey: ["manager", "namespace", cluster, namespace],
    queryFn: () => api.namespaceOverview(cluster, namespace),
    refetchInterval: 30_000,
  });
  const scope = `cluster=${encodeURIComponent(cluster)}&namespace=${encodeURIComponent(namespace)}`;
  const data = overview.data;
  return (
    <div className="mx-auto flex w-full max-w-5xl flex-col gap-8 p-4 sm:p-6">
      <header className="flex flex-wrap items-start justify-between gap-3">
        <div className="flex min-w-0 flex-col gap-1">
          <h2 className="break-all text-lg font-semibold">{namespace}</h2>
          {data && (
            <p className="text-sm text-muted">
              {plural(data.pods, "active pod")}
              {data.created && `, created ${age(data.created)} ago`}
              {data.terminating && <span className="text-warning">, being deleted</span>}
            </p>
          )}
        </div>
        <div className="flex flex-wrap gap-2">
          {can("investigate", cluster, namespace) && (
            <ProductLink href={`/doctor?${scope}`} className={secondaryButton}>
              Investigate
            </ProductLink>
          )}
          <ProductLink href={`/map?${scope}`} className={secondaryButton}>
            Open Map
          </ProductLink>
        </div>
      </header>

      <Section title="Workload Health">
        {health.isPending && <SkeletonRows rows={2} />}
        {health.error && !health.data && <ErrorState title="Health did not load" error={health.error} onRetry={() => health.refetch()} />}
        {health.data && (health.data.total > 0 ? <Health cluster={cluster} health={health.data} /> : <p className="text-sm text-muted">Nothing runs in this namespace</p>)}
      </Section>

      {overview.isPending && <SkeletonRows rows={6} />}
      {overview.error && !data && <ErrorState title="Usage and quotas did not load" error={overview.error} onRetry={() => overview.refetch()} />}
      {data && (
        <>
          {data.pods > 0 && (
            <Section title="Usage">
              <div className="grid gap-3 sm:grid-cols-2">
                <Usage label="CPU" measure={data.cpu} show={cores} />
                <Usage label="Memory" measure={data.memory} show={bytes} />
              </div>
              {data.metrics_error && <p className="text-sm text-muted">{data.metrics_error}</p>}
            </Section>
          )}
          <Section title="Quotas">
            {data.quotas.length === 0 && !data.unchecked.includes("quotas") && <p className="text-sm text-muted">No quota limits this namespace</p>}
            {data.quotas.map((quota) => (
              <div key={quota.name} className="rounded-lg border border-border">
                <p className="border-b border-border px-4 py-2 text-sm font-medium">{quota.name}</p>
                <ul className="grid sm:grid-cols-2">
                  {quota.items.map((item) => (
                    <QuotaRow key={item.resource} item={item} />
                  ))}
                </ul>
              </div>
            ))}
          </Section>
          {data.limits.length > 0 && (
            <Section title="Default Limits">
              <ul className="flex flex-col divide-y divide-border rounded-lg border border-border">
                {data.limits.map((rule) => (
                  <li key={`${rule.name}/${rule.type}/${rule.resource}`} className="flex flex-wrap items-baseline justify-between gap-x-4 px-4 py-2.5 text-sm">
                    <span>
                      {rule.type} <span className="font-mono text-[13px]">{rule.resource}</span>
                    </span>
                    <span className="text-muted">{limitText(rule)}</span>
                  </li>
                ))}
              </ul>
            </Section>
          )}
          {data.unchecked.length > 0 && <p className="text-sm text-warning">Could not read {data.unchecked.join(", ")}</p>}
        </>
      )}

      <Section
        title="Recent Warnings"
        action={
          <Link href={`/timeline?${scope}`} className="text-sm text-accent hover:underline">
            Open Timeline
          </Link>
        }
      >
        <Warnings cluster={cluster} namespace={namespace} />
      </Section>

      <Section title="Resources">
        <div className="flex flex-wrap gap-2">
          {KINDS.map(([key, label]) => (
            <button key={key} type="button" onClick={() => onKind(key)} className={secondaryButton}>
              {label}
            </button>
          ))}
        </div>
      </Section>
    </div>
  );
}

/** Every namespace, the ones with problems first, to pick one from. */
function AllNamespaces({ cluster, namespaces, onNamespace }: { cluster: string; namespaces: string[]; onNamespace: (namespace: string) => void }) {
  const health = useClusterHealth(cluster, null);
  const problems = byNamespace(health.data?.unhealthy ?? []);
  const troubled = new Set(problems.map((p) => p.namespace));
  const rows = [
    ...problems.filter((p) => namespaces.includes(p.namespace)),
    ...namespaces.filter((n) => !troubled.has(n)).map((namespace) => ({ namespace, failing: 0, degraded: 0 })),
  ];
  return (
    <div className="mx-auto flex w-full max-w-3xl flex-col gap-4 p-4 sm:p-6">
      <div className="flex flex-col gap-1">
        <h2 className="text-lg font-semibold">Namespaces</h2>
        <p className="text-sm text-muted">Pick one to see its health, usage, quotas and warnings</p>
      </div>
      {health.error && !health.data && <p className="text-sm text-warning">Workload health did not load, so problems are not marked here</p>}
      <ul className="flex flex-col divide-y divide-border rounded-lg border border-border">
        {rows.map((row) => (
          <li key={row.namespace}>
            <button type="button" onClick={() => onNamespace(row.namespace)} className="flex w-full items-center justify-between gap-3 px-4 py-2.5 text-left text-sm transition-colors hover:bg-surface">
              <span className="break-all font-medium">{row.namespace}</span>
              {row.failing + row.degraded > 0 && (
                <span className={`flex shrink-0 items-center gap-2 ${row.failing ? "text-danger" : "text-warning"}`}>
                  <Dot tone={row.failing ? "critical" : "warning"} />
                  {healthLabel({ failing: row.failing, degraded: row.degraded, total: 1 })}
                </span>
              )}
            </button>
          </li>
        ))}
      </ul>
    </div>
  );
}

/** Cluster Manager's first entry: how one namespace is doing, and the way to everything in it. */
export function NamespaceOverviewPage({
  cluster,
  namespace,
  namespaces,
  loading,
  onNamespace,
  onKind,
}: {
  cluster: string;
  /** "" for all of them. */
  namespace: string;
  namespaces: string[];
  loading: boolean;
  onNamespace: (namespace: string) => void;
  onKind: (key: string) => void;
}) {
  if (namespace) return <OneNamespace key={`${cluster}|${namespace}`} cluster={cluster} namespace={namespace} onKind={onKind} />;
  if (loading) return <SkeletonRows rows={10} className="p-6" />;
  if (namespaces.length === 0) return <EmptyState className="h-full" title="No Namespaces to Show" text="The namespaces of this cluster could not be listed" />;
  return <AllNamespaces cluster={cluster} namespaces={namespaces} onNamespace={onNamespace} />;
}
