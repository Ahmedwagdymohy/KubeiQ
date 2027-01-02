"use client";

import { useQuery } from "@tanstack/react-query";
import Link from "next/link";

import { objectHref } from "@/components/cost/overview";
import { Card, Figure, money, share } from "@/components/cost/shared";
import { EmptyState, ErrorState, SkeletonRows } from "@/components/states";
import { Dot } from "@/components/ui";
import { api, type CostAutoscaling, type ScalingAdvice } from "@/lib/api";

const NAME: Record<CostAutoscaling["autoscaler"], string> = {
  karpenter: "Karpenter",
  cluster_autoscaler: "Cluster Autoscaler",
  none: "None found",
};
const TONE: Record<ScalingAdvice["tone"], [string, string]> = {
  blocks: ["critical", "Holds nodes"],
  limits: ["warning", "Limits savings"],
  info: ["info", "Good to know"],
};

function Item({ a, cluster, currency }: { a: ScalingAdvice; cluster: string; currency: string }) {
  const [tone, label] = TONE[a.tone];
  return (
    <li className="flex gap-3 border-b border-border px-4 py-4 last:border-0">
      <span className="flex h-6 items-center">
        <Dot tone={tone} label={label} />
      </span>
      <div className="flex min-w-0 flex-1 flex-col gap-2">
        <div className="flex flex-wrap items-baseline justify-between gap-x-4 gap-y-1">
          <h3 className="font-semibold">{a.title}</h3>
          <span className="text-xs font-medium text-subtle">{label}</span>
        </div>
        <p className="max-w-3xl text-sm text-muted">{a.text}</p>
        {a.objects.length > 0 && (
          <p className="flex flex-wrap gap-x-3 gap-y-1 text-sm">
            {a.objects.map((o) => {
              const href = objectHref(cluster, o.kind, o.namespace, o.name);
              const text = (
                <>
                  <span className="text-muted">{o.kind}</span> <span className="font-mono text-[13px]">{o.namespace ? `${o.namespace}/${o.name}` : o.name}</span>
                </>
              );
              return href ? (
                <Link key={`${o.kind}/${o.namespace}/${o.name}`} href={href} className="hover:underline">
                  {text}
                </Link>
              ) : (
                <span key={`${o.kind}/${o.namespace}/${o.name}`}>{text}</span>
              );
            })}
            {a.more > 0 && <span className="text-subtle">and {a.more} more</span>}
          </p>
        )}
        {a.nodes.length > 0 && (
          <p className="text-sm text-muted">
            Holds {a.nodes.length} {a.nodes.length === 1 ? "node" : "nodes"}
            {a.monthly > 0 && (
              <>
                {" "}
                with about <span className="font-medium text-fg">{money(a.monthly, currency)}</span> a month of unused room
              </>
            )}
            : <span className="break-all font-mono text-[13px]">{a.nodes.slice(0, 6).join(", ")}</span>
            {a.nodes.length > 6 && ` and ${a.nodes.length - 6} more`}
          </p>
        )}
        <p className="max-w-3xl text-sm">
          <span className="font-medium">What to do:</span> {a.todo}
        </p>
      </div>
    </li>
  );
}

/**
 * The autoscaler advisor (ADR 0066): what keeps mostly-empty nodes in the cluster, naming the
 * object each time. KubeiQ advises here and changes nothing.
 */
export function AutoscalingView({ cluster }: { cluster: string }) {
  const scaling = useQuery({ queryKey: ["cost-autoscaling", cluster], queryFn: () => api.costAutoscaling(cluster), staleTime: 60_000, retry: false });
  if (scaling.isPending) return <SkeletonRows rows={6} />;
  if (scaling.isError) return <ErrorState title="The advisor did not load" error={scaling.error} onRetry={() => scaling.refetch()} />;
  const s = scaling.data;
  const blocking = s.advice.filter((a) => a.tone === "blocks").length;
  return (
    <div className="flex flex-col gap-6">
      <div className="grid gap-4 md:grid-cols-3">
        <Card title="Node autoscaler">
          <Figure>{NAME[s.autoscaler]}</Figure>
          <p className="text-sm text-muted">{s.autoscaler === "none" ? "One your cloud runs for you does not show up inside the cluster." : "KubeiQ reads its settings. It never changes them."}</p>
        </Card>
        <Card title="Paid for and not requested, a month">
          <Figure>{money(s.idle_monthly, s.currency)}</Figure>
          <p className="text-sm text-muted">{share(s.idle_share)} of what the nodes cost. An estimate: this is what removing nodes could reach.</p>
        </Card>
        <Card title="Holding nodes in place">
          <Figure>{blocking}</Figure>
          <p className="text-sm text-muted">{blocking === 0 ? "Nothing KubeiQ checks stops a node from being removed." : "Each stops an autoscaler from emptying the nodes it names."}</p>
        </Card>
      </div>
      {s.advice.length === 0 ? (
        <EmptyState
          title="Nothing Holds the Nodes"
          text="No disruption budget at zero, no pod or node marked to stay, and no autoscaler that cannot work. KubeiQ checks budgets, annotations, Karpenter node pools and pod autoscalers."
        />
      ) : (
        <ul className="rounded-lg border border-border">
          {s.advice.map((a) => (
            <Item key={`${a.kind}/${a.title}`} a={a} cluster={cluster} currency={s.currency} />
          ))}
        </ul>
      )}
    </div>
  );
}
