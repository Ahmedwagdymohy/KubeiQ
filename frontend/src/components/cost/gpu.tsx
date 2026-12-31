"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import Link from "next/link";

import { objectHref } from "@/components/cost/overview";
import { BasisTag, Card, Figure, money, ShareBar, TD, TH } from "@/components/cost/shared";
import { secondaryButton } from "@/components/settings/fields";
import { EmptyState, ErrorState, SkeletonRows } from "@/components/states";
import { Terminal, TimeAgo } from "@/components/ui";
import { useMe } from "@/hooks/use-me";
import { api, type GpuReport, type GpuWorkload } from "@/lib/api";

const ROLE: Record<GpuWorkload["role"], string> = { notebook: "Notebook", model_server: "Model server", training: "Training", other: "" };
const SHARING = { whole: "Whole GPUs", time_sliced: "Time-sliced", mig: "MIG" } as const;
const FLAG: Record<GpuWorkload["flags"][number], [string, string]> = {
  idle: ["Idle for half an hour", "text-warning"],
  notebook: ["Notebook left running", "text-warning"],
  pending: ["Waiting for a GPU", "text-fg"],
  oom: ["Ran out of memory", "text-danger"],
};
const count = (n: number) => (Number.isInteger(n) ? String(n) : n.toFixed(1));

/** Why there are no use figures, and what would bring them. Never a guess in their place. */
function Exporter({ cluster, dcgm }: { cluster: string; dcgm: GpuReport["dcgm"] }) {
  const admin = useMe().data?.role === "admin";
  const queryClient = useQueryClient();
  const confirm = useMutation({
    mutationFn: async (namespace: string | null) => api.saveCostSources(cluster, { ...(await api.costSources(cluster)), dcgm_namespace: namespace }),
    onSuccess: () => void queryClient.invalidateQueries({ queryKey: ["cost-gpu", cluster] }),
  });
  if (dcgm.state === "read") return null;
  const where = dcgm.namespace ?? "its namespace";
  const text = {
    none: "Kubernetes knows who was given a GPU, not whether it is busy. Install NVIDIA's DCGM exporter and KubeiQ shows the use and memory of each GPU, and which are idle.",
    found: admin
      ? "Pods here look like NVIDIA's DCGM exporter. KubeiQ reads them only after an admin confirms the namespace is theirs: a pod anyone starts could otherwise report any GPU as idle."
      : "Pods here look like NVIDIA's DCGM exporter. An admin has to confirm their namespace before KubeiQ reads GPU use from them.",
    forbidden: `The DCGM exporter runs in ${where}, and KubeiQ's account may not read it. Run this once to let it. It allows reading pages of the pods in that one namespace, nothing more.`,
    error: `KubeiQ got no answer from a DCGM exporter in ${where}, so use figures are missing for now.`,
  }[dcgm.state];
  return (
    <div className="flex flex-col gap-3 rounded-lg bg-surface-2 px-4 py-3">
      <p className="max-w-3xl text-sm">{text}</p>
      {dcgm.grant && <Terminal commands={[dcgm.grant]} />}
      {admin && dcgm.namespace === null && dcgm.suggested.length > 0 && (
        <ul className="flex flex-col gap-2 text-sm">
          {dcgm.suggested.map((namespace) => (
            <li key={namespace} className="flex flex-wrap items-center gap-3">
              <span className="font-mono text-[13px]">{namespace}</span>
              <button type="button" disabled={confirm.isPending} onClick={() => confirm.mutate(namespace)} className={secondaryButton}>
                Read GPU Use From Here
              </button>
            </li>
          ))}
        </ul>
      )}
      {admin && dcgm.namespace !== null && (
        <p className="text-sm">
          <button type="button" disabled={confirm.isPending} onClick={() => confirm.mutate(null)} className="font-medium text-accent hover:underline">
            Stop Reading {dcgm.namespace}
          </button>
        </p>
      )}
      {confirm.error && <p className="text-sm text-danger">{confirm.error.message}</p>}
    </div>
  );
}

/** GPUs (ADR 0066): who holds them, what that costs, how busy they are and what waits for one. */
export function GpuView({ cluster }: { cluster: string }) {
  const gpus = useQuery({ queryKey: ["cost-gpu", cluster], queryFn: () => api.costGpu(cluster), staleTime: 30_000 });
  if (gpus.isPending) return <SkeletonRows rows={6} />;
  if (gpus.isError) return <ErrorState title="GPUs did not load" error={gpus.error} onRetry={() => gpus.refetch()} />;
  const g = gpus.data;
  if (g.gpus === 0 && g.workloads.length === 0 && g.waiting.length === 0) {
    return <EmptyState title="No GPUs in This Cluster" text="When a node offers GPUs, this page shows who holds them, what that costs and which sit idle." />;
  }
  const measured = g.dcgm.state === "read";
  return (
    <div className="flex flex-col gap-6">
      <div className="grid gap-4 md:grid-cols-3">
        <Card title="GPUs given to workloads">
          <Figure>
            {count(g.requested)} of {count(g.gpus)}
          </Figure>
          <ShareBar value={g.gpus ? g.requested / g.gpus : 0} />
          <p className="text-sm text-muted">About {money(g.monthly, g.currency)} a month for the GPUs, an estimate.</p>
        </Card>
        <Card title="Given to nobody, a month">
          <Figure>{money(g.unallocated_monthly, g.currency)}</Figure>
          <p className="text-sm text-muted">GPUs on running nodes that no pod asked for.</p>
        </Card>
        <Card title="Held and idle, a month">
          <Figure>{measured ? money(g.idle_monthly, g.currency) : "Not measured"}</Figure>
          <p className="text-sm text-muted">{measured ? "Held for over an hour and under 5% busy at every reading of the last half hour." : "This needs the DCGM exporter."}</p>
        </Card>
      </div>

      <Exporter cluster={cluster} dcgm={g.dcgm} />

      {g.workloads.length > 0 && (
        <section className="flex flex-col gap-3">
          <h2 className="font-semibold">Workloads Holding GPUs</h2>
          <div className="overflow-x-auto rounded-lg border border-border">
            <table className="w-full min-w-[760px] border-collapse">
              <thead>
                <tr className="border-b border-border">
                  <th className={TH}>Workload</th>
                  <th className={TH}>GPUs</th>
                  <th className={TH}>Busy now</th>
                  <th className={TH}>GPU memory</th>
                  <th className={TH}>Holding since</th>
                  <th className={TH}>A month</th>
                  <th className={TH} />
                </tr>
              </thead>
              <tbody>
                {g.workloads.map((w) => {
                  const href = objectHref(cluster, w.kind, w.namespace, w.name);
                  return (
                    <tr key={`${w.namespace}/${w.kind}/${w.name}`} className="border-b border-border last:border-0">
                      <td className={TD}>
                        <span className="flex flex-col gap-0.5">
                          {href ? (
                            <Link href={href} className="font-mono text-[13px] hover:underline">
                              {w.name}
                            </Link>
                          ) : (
                            <span className="font-mono text-[13px]">{w.name}</span>
                          )}
                          <span className="text-xs text-subtle">
                            {[ROLE[w.role], `${w.kind} in ${w.namespace}`, `${w.pods} ${w.pods === 1 ? "pod" : "pods"}`].filter(Boolean).join(", ")}
                          </span>
                        </span>
                      </td>
                      <td className={`${TD} tabular-nums`}>{count(w.gpus)}</td>
                      <td className={`${TD} tabular-nums`}>{w.reading ? `${Math.round(w.reading.percent)}%` : <span className="text-subtle">Not measured</span>}</td>
                      <td className={`${TD} tabular-nums`}>{w.reading ? `${w.reading.memory_gb.toFixed(1)} GB` : ""}</td>
                      <td className={TD}>
                        <TimeAgo value={w.since} className="text-muted" />
                      </td>
                      <td className={`${TD} whitespace-nowrap font-medium tabular-nums`}>{money(w.monthly, g.currency)}</td>
                      <td className={TD}>
                        <span className="flex flex-col gap-0.5">
                          {w.flags.map((flag) => (
                            <span key={flag} className={`whitespace-nowrap text-xs font-medium ${FLAG[flag][1]}`}>
                              {FLAG[flag][0]}
                            </span>
                          ))}
                        </span>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        </section>
      )}

      {g.waiting.length > 0 && (
        <section className="flex flex-col gap-3">
          <h2 className="font-semibold">Waiting for a GPU</h2>
          <ul className="rounded-lg border border-border">
            {g.waiting.map((w) => (
              <li key={`${w.namespace}/${w.name}`} className="flex flex-col gap-1 border-b border-border px-4 py-3 last:border-0">
                <span className="flex flex-wrap items-baseline gap-x-3 gap-y-1 text-sm">
                  <span className="font-mono text-[13px]">
                    {w.namespace}/{w.name}
                  </span>
                  <span className="text-muted">
                    {count(w.gpus)} {w.gpus === 1 ? "GPU" : "GPUs"}
                    {w.queue ? `, queue ${w.queue}` : ""}
                  </span>
                  <TimeAgo value={w.since} className="text-subtle" />
                </span>
                <span className="break-words text-sm text-muted">{w.reason}</span>
              </li>
            ))}
          </ul>
        </section>
      )}

      {g.nodes.length > 0 && (
        <section className="flex flex-col gap-3">
          <h2 className="font-semibold">GPU Nodes</h2>
          <div className="overflow-x-auto rounded-lg border border-border">
            <table className="w-full min-w-[720px] border-collapse">
              <thead>
                <tr className="border-b border-border">
                  <th className={TH}>Node</th>
                  <th className={TH}>GPU</th>
                  <th className={TH}>Given out</th>
                  <th className={TH}>GPUs, a month</th>
                  <th className={TH}>Given to nobody</th>
                </tr>
              </thead>
              <tbody>
                {g.nodes.map((n) => (
                  <tr key={n.name} className="border-b border-border last:border-0">
                    <td className={TD}>
                      <span className="flex flex-col gap-0.5">
                        <span className="break-all font-mono text-[13px]">{n.name}</span>
                        <span className="text-xs text-subtle">{n.instance ?? "Instance type unknown"}</span>
                      </span>
                    </td>
                    <td className={TD}>
                      <span className="flex flex-col gap-0.5">
                        <span>{n.model ?? "Model not labelled"}</span>
                        <span className="text-xs text-subtle">{SHARING[n.sharing]}</span>
                      </span>
                    </td>
                    <td className={`${TD} tabular-nums`}>
                      {count(n.requested)} of {count(n.gpus)}
                    </td>
                    <td className={TD}>
                      <span className="flex items-center gap-2 tabular-nums">
                        {money(n.monthly, g.currency)} <BasisTag basis={n.basis} />
                      </span>
                    </td>
                    <td className={`${TD} tabular-nums ${n.unallocated_monthly > 0 ? "font-medium" : "text-subtle"}`}>{money(n.unallocated_monthly, g.currency)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <p className="max-w-3xl text-sm text-subtle">
            Estimates. A node&apos;s price is split over its cores, memory and GPUs, so the GPU part is KubeiQ&apos;s share of it, not a line on your bill.
          </p>
        </section>
      )}
    </div>
  );
}
