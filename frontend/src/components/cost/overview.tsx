"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";

import { BasisTag, Card, Figure, INPUT, money, share, ShareBar, TD, TH } from "@/components/cost/shared";
import { secondaryButton } from "@/components/settings/fields";
import { ProductLink } from "@/components/shared/product-link";
import { ErrorState, SkeletonRows } from "@/components/states";
import { useToast } from "@/components/toast";
import { Terminal } from "@/components/ui";
import { useMe } from "@/hooks/use-me";
import { api, type CostGroup, type CostReport, type CostRow, type CostService, type CostTrend } from "@/lib/api";
import { bytes, cores } from "@/lib/usage";

const GROUPS: [CostGroup, string][] = [
  ["namespace", "Namespace"],
  ["workload", "Workload"],
  ["label", "Label"],
  ["node", "Node"],
];

const KINDS: Record<string, string> = {
  Deployment: "apps/v1/deployments",
  StatefulSet: "apps/v1/statefulsets",
  DaemonSet: "apps/v1/daemonsets",
  Job: "batch/v1/jobs",
  CronJob: "batch/v1/cronjobs",
  Pod: "core/v1/pods",
  Service: "core/v1/services",
  PersistentVolumeClaim: "core/v1/persistentvolumeclaims",
  PodDisruptionBudget: "policy/v1/poddisruptionbudgets",
  HorizontalPodAutoscaler: "autoscaling/v2/horizontalpodautoscalers",
};

/** The object in Cluster Manager, for rows that are one. */
export function objectHref(cluster: string, kind: string | null, namespace: string | null, name: string): string | null {
  const key = kind ? KINDS[kind] : null;
  if (!key || !namespace) return null;
  return `/manager?${new URLSearchParams({ cluster, kind: key, name, in: namespace, namespace })}`;
}

/** What each of the last days cost. A day KubeiQ did not see all of is drawn lighter and says so. */
function Days({ trend }: { trend: CostTrend }) {
  const points = trend.points.slice(-30);
  if (points.length < 2) {
    return <p className="text-sm text-subtle">The daily trend appears once KubeiQ has watched this cluster for two days.</p>;
  }
  const most = Math.max(...points.map((p) => p.cost), 0.0001);
  return (
    <div className="flex flex-col gap-2">
      <div className="flex h-28 items-end gap-1" role="img" aria-label={`Cost of each of the last ${points.length} days`}>
        {points.map((p) => {
          const partial = p.hours < 23;
          return (
            <span
              key={p.day}
              title={`${p.day}: ${money(p.cost, trend.currency)}${partial ? `, from ${Math.round(p.hours)} of 24 hours seen` : ""}`}
              className={`min-w-1 flex-1 rounded-t ${partial ? "bg-accent/40" : "bg-accent"}`}
              style={{ height: `${Math.max(2, (p.cost / most) * 100)}%` }}
            />
          );
        })}
      </div>
      <div className="flex justify-between text-xs text-subtle">
        <span>{points[0].day}</span>
        <span>Lighter days were only partly seen</span>
        <span>{points[points.length - 1].day}</span>
      </div>
    </div>
  );
}

/** A Service that looks like OpenCost. KubeiQ reads none until an admin says which one is theirs. */
function Suggested({ cluster, found }: { cluster: string; found: CostReport["opencost"]["suggested"] }) {
  const queryClient = useQueryClient();
  const toast = useToast();
  const use = useMutation({
    mutationFn: async (service: CostService) => {
      const now = await api.costSources(cluster);
      return api.saveCostSources(cluster, { ...now, opencost: service });
    },
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ["cost-report"] });
      toast("KubeiQ reads prices from that OpenCost now");
    },
  });
  return (
    <div className="flex flex-col gap-2 rounded-lg bg-surface px-4 py-3 text-sm">
      <p>
        {found.length === 1 ? "A Service in this cluster looks" : "Services in this cluster look"} like OpenCost. KubeiQ reads prices from one only after an admin confirms it is theirs: anyone
        who may create a Service could otherwise set the prices on this page.
      </p>
      <ul className="flex flex-col gap-2">
        {found.map((s) => (
          <li key={`${s.namespace}/${s.name}`} className="flex flex-wrap items-center gap-3">
            <span className="font-mono text-[13px]">
              {s.namespace}/{s.name}:{s.port}
            </span>
            <button type="button" disabled={use.isPending} onClick={() => use.mutate(s)} className={secondaryButton}>
              Use This OpenCost
            </button>
          </li>
        ))}
      </ul>
      {use.error && <p className="text-danger">{use.error.message}</p>}
    </div>
  );
}

/** The OpenCost in this cluster: whether its prices are used, and what to do when they cannot be read. */
function OpenCost({ cluster, state, admin }: { cluster: string; state: CostReport["opencost"]; admin: boolean }) {
  const queryClient = useQueryClient();
  const stop = useMutation({
    mutationFn: async () => api.saveCostSources(cluster, { ...(await api.costSources(cluster)), opencost: null }),
    onSuccess: () => void queryClient.invalidateQueries({ queryKey: ["cost-report"] }),
  });
  if (state.name === null) return admin && state.suggested.length > 0 ? <Suggested cluster={cluster} found={state.suggested} /> : null;
  const from = (
    <span className="font-mono text-[13px]">
      {state.namespace}/{state.name}
    </span>
  );
  if (state.used) {
    return (
      <p className="rounded-lg bg-surface px-4 py-3 text-sm text-muted">
        KubeiQ uses the price OpenCost ({from}) gives for {state.nodes} {state.nodes === 1 ? "node" : "nodes"}. An admin confirmed that Service.{" "}
        {admin && (
          <button type="button" disabled={stop.isPending} onClick={() => stop.mutate()} className="font-medium text-accent hover:underline">
            Stop Using It
          </button>
        )}
      </p>
    );
  }
  if (!state.error) return null; // confirmed and turned off under Prices: nothing to say
  return (
    <div className="flex flex-col gap-2 rounded-lg bg-surface px-4 py-3 text-sm">
      <p>
        KubeiQ could not take the prices of OpenCost ({from}): {state.error.charAt(0).toLowerCase() + state.error.slice(1)}. The numbers below use KubeiQ&apos;s own prices.
      </p>
      {state.grant && (
        <>
          <p className="text-muted">To let KubeiQ read that one service, run this against the cluster:</p>
          <Terminal commands={[state.grant]} />
        </>
      )}
      {admin && (
        <p>
          <button type="button" disabled={stop.isPending} onClick={() => stop.mutate()} className="font-medium text-accent hover:underline">
            Stop Using It
          </button>
        </p>
      )}
    </div>
  );
}

function Usage({ request, usage, format }: { request: number; usage: number | null; format: (n: number) => string }) {
  if (!request && usage === null) return <span className="text-subtle">None</span>;
  return (
    <span className="whitespace-nowrap tabular-nums">
      {format(request)}
      {usage !== null && <span className="text-subtle"> · uses {format(usage)}</span>}
    </span>
  );
}

function Rows({ report, cluster }: { report: CostReport; cluster: string }) {
  const [all, setAll] = useState(false);
  const total = report.rows.reduce((sum, r) => sum + r.monthly, 0) || 1;
  const shown = all ? report.rows : report.rows.slice(0, 25);
  if (report.rows.length === 0) return <p className="px-3 py-6 text-sm text-muted">Nothing runs here that costs money.</p>;
  const name = (r: CostRow) => {
    const href = objectHref(cluster, r.kind, r.namespace, r.name);
    const text = report.group === "workload" ? <span className="font-mono text-[13px]">{r.name}</span> : <span className="font-medium">{r.name}</span>;
    return (
      <span className="flex flex-col gap-0.5">
        {href ? (
          <ProductLink href={href} plain="" className="w-fit hover:text-accent">
            {text}
          </ProductLink>
        ) : (
          text
        )}
        {report.group === "workload" && (
          <span className="text-xs text-subtle">
            {r.kind} in {r.namespace}
          </span>
        )}
      </span>
    );
  };
  return (
    <div className="overflow-x-auto">
      <table className="w-full min-w-[720px] border-collapse">
        <thead>
          <tr className="border-b border-border">
            <th className={TH}>{GROUPS.find(([g]) => g === report.group)?.[1]}</th>
            <th className={`${TH} w-56`}>A month</th>
            <th className={TH}>CPU requested</th>
            <th className={TH}>Memory requested</th>
            <th className={`${TH} text-right`}>Pods</th>
            <th className={TH}>Priced by</th>
          </tr>
        </thead>
        <tbody>
          {shown.map((r) => (
            <tr key={r.key} className="border-b border-border last:border-0">
              <td className={TD}>{name(r)}</td>
              <td className={TD}>
                <span className="flex flex-col gap-1.5">
                  <span className="flex justify-between gap-3 tabular-nums">
                    <span className="font-semibold">{money(r.monthly, report.currency)}</span>
                    <span className="text-subtle">{share(r.monthly / total)}</span>
                  </span>
                  <ShareBar value={r.monthly / total} />
                </span>
              </td>
              <td className={TD}>
                <Usage request={r.cpu_request} usage={r.cpu_usage} format={cores} />
              </td>
              <td className={TD}>
                <Usage request={r.memory_request} usage={r.memory_usage} format={bytes} />
              </td>
              <td className={`${TD} text-right tabular-nums`}>{r.pods}</td>
              <td className={TD}>
                <BasisTag basis={r.basis} />
              </td>
            </tr>
          ))}
        </tbody>
      </table>
      {report.rows.length > shown.length && (
        <button type="button" onClick={() => setAll(true)} className="px-3 py-3 text-sm font-medium text-accent hover:underline">
          Show all {report.rows.length}
        </button>
      )}
    </div>
  );
}

function Fleet({ current }: { current: string }) {
  const fleet = useQuery({ queryKey: ["cost-fleet"], queryFn: api.costFleet, staleTime: 60_000 });
  if (!fleet.data || fleet.data.clusters.length < 2) return null;
  const f = fleet.data;
  return (
    <section className="flex flex-col gap-3">
      <div className="flex flex-wrap items-baseline justify-between gap-2">
        <h2 className="font-semibold">All Clusters</h2>
        <span className="text-sm text-muted">
          About <span className="font-semibold text-fg">{money(f.monthly, f.currency)}</span> a month, {money(f.idle_monthly, f.currency)} of it idle
        </span>
      </div>
      <div className="overflow-x-auto rounded-lg border border-border">
        <table className="w-full min-w-[560px] border-collapse">
          <thead>
            <tr className="border-b border-border">
              <th className={TH}>Cluster</th>
              <th className={TH}>A month</th>
              <th className={TH}>Idle</th>
              <th className={`${TH} text-right`}>Nodes</th>
              <th className={TH}>Priced by</th>
            </tr>
          </thead>
          <tbody>
            {f.clusters.map((c) => (
              <tr key={c.cluster_id} className="border-b border-border last:border-0">
                <td className={TD}>
                  <span className={`font-mono text-[13px] ${c.cluster_id === current ? "font-semibold" : ""}`}>{c.name}</span>
                </td>
                {c.monthly === null ? (
                  <td className={`${TD} text-muted`} colSpan={4}>
                    No number: {c.error}
                  </td>
                ) : (
                  <>
                    <td className={`${TD} font-semibold tabular-nums`}>{money(c.monthly, f.currency)}</td>
                    <td className={`${TD} tabular-nums`}>
                      {money(c.idle_monthly ?? 0, f.currency)}
                      {c.idle_share !== null && <span className="text-subtle"> · {share(c.idle_share)}</span>}
                    </td>
                    <td className={`${TD} text-right tabular-nums`}>{c.nodes}</td>
                    <td className={TD}>{c.basis && <BasisTag basis={c.basis} />}</td>
                  </>
                )}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </section>
  );
}

export function OverviewView({ cluster }: { cluster: string }) {
  const admin = useMe().data?.role === "admin";
  const [group, setGroup] = useState<CostGroup>("namespace");
  const [label, setLabel] = useState<string | null>(null);
  const labels = useQuery({ queryKey: ["cost-labels", cluster], queryFn: () => api.costLabels(cluster), enabled: group === "label", staleTime: 60_000 });
  const chosen = label ?? labels.data?.[0] ?? null;
  const report = useQuery({
    queryKey: ["cost-report", cluster, group, group === "label" ? chosen : null],
    queryFn: () => api.costReport(cluster, group, chosen),
    enabled: group !== "label" || Boolean(chosen),
    staleTime: 30_000,
    placeholderData: (previous) => previous,
  });
  const trend = useQuery({ queryKey: ["cost-trend", cluster], queryFn: () => api.costTrend(cluster), staleTime: 300_000 });

  if (report.isPending && (group !== "label" || chosen)) return <SkeletonRows rows={8} />;
  if (report.error && !report.data) return <ErrorState title="The cost of this cluster did not load" error={report.error} onRetry={() => report.refetch()} />;
  const r = report.data;
  if (!r) return <p className="text-sm text-muted">No pod in view carries a label to group by.</p>;
  const groups = GROUPS.filter(([g]) => g !== "node" || r.whole);
  const gaps = Object.entries(r.gaps);

  return (
    <div className="flex flex-col gap-6">
      <div className="grid gap-4 md:grid-cols-2 xl:grid-cols-4">
        <Card title={r.whole ? "This cluster, a month" : "Your namespaces, a month"}>
          <Figure>{money(r.monthly, r.currency)}</Figure>
          <span className="text-xs text-subtle">If it keeps running as it does now</span>
        </Card>
        {r.whole && r.idle_monthly !== null && (
          <Card title="Idle">
            <span className="flex items-baseline gap-2">
              <Figure>{money(r.idle_monthly, r.currency)}</Figure>
              {r.idle_share !== null && <span className="text-sm font-medium text-muted">{share(r.idle_share)} of compute</span>}
            </span>
            <span className="text-xs text-subtle">Node capacity that no workload reserves or uses</span>
          </Card>
        )}
        {r.whole && r.compute_monthly !== null && (
          <Card title="Where it goes">
            <dl className="flex flex-col gap-1 text-sm">
              {(
                [
                  ["Nodes", r.compute_monthly],
                  ["Storage", r.storage_monthly],
                  ["Load balancers", r.network_monthly],
                ] as const
              ).map(([name, value]) => (
                <div key={name} className="flex justify-between gap-3">
                  <dt className="text-muted">{name}</dt>
                  <dd className="font-medium tabular-nums">{money(value, r.currency)}</dd>
                </div>
              ))}
            </dl>
          </Card>
        )}
        <Card title="Last 30 days" className={r.whole ? "" : "md:col-span-1 xl:col-span-3"}>
          {trend.data ? <Days trend={trend.data} /> : <SkeletonRows rows={3} />}
        </Card>
      </div>

      {r.whole && <OpenCost cluster={cluster} state={r.opencost} admin={admin} />}

      {(r.notes.length > 0 || gaps.length > 0) && (
        <ul className="flex flex-col gap-1 rounded-lg bg-surface px-4 py-3 text-sm text-muted">
          {r.notes.map((note) => (
            <li key={note}>{note}</li>
          ))}
          {gaps.map(([kind, why]) => (
            <li key={kind}>
              Not counted: {kind}. {why}
            </li>
          ))}
        </ul>
      )}

      <section className="flex flex-col gap-3">
        <div className="flex flex-wrap items-center gap-3">
          <h2 className="mr-auto font-semibold">Who Is Charged</h2>
          {group === "label" && labels.data && labels.data.length > 0 && (
            <select aria-label="Label to group by" value={chosen ?? ""} onChange={(e) => setLabel(e.target.value)} className={`${INPUT} font-mono text-[13px]`}>
              {labels.data.map((key) => (
                <option key={key}>{key}</option>
              ))}
            </select>
          )}
          <div role="group" aria-label="Group by" className="flex rounded-lg border border-control p-0.5">
            {groups.map(([key, text]) => (
              <button
                key={key}
                type="button"
                aria-pressed={group === key}
                onClick={() => setGroup(key)}
                className={`h-8 rounded-md px-3 text-sm font-medium transition-colors ${group === key ? "bg-surface-2 text-fg" : "text-muted hover:text-fg"}`}
              >
                {text}
              </button>
            ))}
          </div>
        </div>
        {r.group !== "node" && (
          <div className="rounded-lg border border-border">
            <Rows report={r} cluster={cluster} />
          </div>
        )}
        {r.group === "node" && (
          <div className="overflow-x-auto rounded-lg border border-border">
            <table className="w-full min-w-[720px] border-collapse">
              <thead>
                <tr className="border-b border-border">
                  <th className={TH}>Node</th>
                  <th className={TH}>Machine</th>
                  <th className={TH}>A month</th>
                  <th className={TH}>Idle</th>
                  <th className={TH}>Reserved</th>
                  <th className={TH}>Priced by</th>
                </tr>
              </thead>
              <tbody>
                {r.nodes.map((n) => (
                  <tr key={n.name} className="border-b border-border last:border-0">
                    <td className={`${TD} font-mono text-[13px]`}>{n.name}</td>
                    <td className={TD}>
                      {n.instance ?? "Unknown"}
                      {n.spot && <span className="text-subtle"> · spot</span>}
                      <span className="block text-xs text-subtle">
                        {cores(n.cores)} cores, {bytes(n.memory)}
                        {n.gpus > 0 ? `, ${n.gpus} GPU` : ""}
                        {n.region ? ` in ${n.region}` : ""}
                      </span>
                    </td>
                    <td className={`${TD} font-semibold tabular-nums`}>{money(n.monthly, r.currency)}</td>
                    <td className={`${TD} tabular-nums`}>
                      {money(n.idle_monthly, r.currency)}
                      <span className="text-subtle"> · {share(n.monthly ? n.idle_monthly / n.monthly : 0)}</span>
                    </td>
                    <td className={`${TD} whitespace-nowrap tabular-nums`}>
                      {share(n.cores ? n.cpu_requested / n.cores : 0)} CPU, {share(n.memory ? n.memory_requested / n.memory : 0)} memory
                    </td>
                    <td className={TD}>
                      <BasisTag basis={n.basis} />
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>

      {r.whole && <Fleet current={cluster} />}
    </div>
  );
}
