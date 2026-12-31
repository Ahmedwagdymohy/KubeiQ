"use client";

import { useQuery } from "@tanstack/react-query";
import { useEffect, useRef } from "react";

import { AutoscalingView } from "@/components/cost/autoscaling";
import { BudgetsView } from "@/components/cost/budgets";
import { GpuView } from "@/components/cost/gpu";
import { OverviewView } from "@/components/cost/overview";
import { PricesView } from "@/components/cost/prices";
import { RightSizingView } from "@/components/cost/rightsizing";
import { SavingsView } from "@/components/cost/savings";
import { SleepView } from "@/components/cost/sleep";
import { useScopedClusters } from "@/components/shell/status-bar";
import { EmptyState } from "@/components/states";
import { Preview } from "@/components/ui";
import { goToHash, useHash } from "@/hooks/use-hash";
import { useMe } from "@/hooks/use-me";
import { api, type CostBasis } from "@/lib/api";

type Tab = "overview" | "savings" | "rightsizing" | "sleep" | "autoscaling" | "gpus" | "budgets" | "prices";
const TABS: [Tab, string][] = [
  ["overview", "Overview"],
  ["savings", "Savings"],
  ["rightsizing", "Right-Sizing"],
  ["sleep", "Sleep"],
  ["autoscaling", "Autoscaling"],
  ["gpus", "GPUs"],
  ["budgets", "Budgets"],
  ["prices", "Prices"],
];

/** In words, what the money on the page rests on: "list prices of 2026-12-31" and the rest. */
function resting(accuracy: Partial<Record<CostBasis, number>>, updated: string): string {
  const parts = (Object.entries(accuracy) as [CostBasis, number][]).sort((a, b) => b[1] - a[1]);
  if (parts.length === 0) return `public list prices read on ${updated}`;
  const said = parts.map(([basis, part]) => {
    const name = basis === "list" ? `public list prices read on ${updated}` : basis === "custom" ? "your own prices" : basis === "opencost" ? "OpenCost" : "generic rates";
    return parts.length === 1 ? name : `${name} (${Math.round(part * 100)}%)`;
  });
  return said.join(", ");
}

/**
 * Cluster Cost (ADR 0060): what the cluster in scope costs a month as it runs now, who is charged,
 * and what is idle. Every number is an estimate, and the page says so before anything else.
 */
export function ClusterCost() {
  const { current } = useScopedClusters();
  const cluster = current?.id ?? null;
  const hash = useHash().slice(1);
  // The price sheet holds what the company negotiated with its cloud: admins only.
  const admin = useMe().data?.role === "admin";
  const tabs = TABS.filter(([key]) => key !== "prices" || admin);
  const tab = tabs.find(([key]) => key === hash)?.[0] ?? "overview"; // in the address, so it can be shared
  const nav = useRef<HTMLElement>(null);
  useEffect(() => {
    nav.current?.querySelector("[aria-current]")?.scrollIntoView({ block: "nearest", inline: "nearest" });
  }, [tab]);
  // The same query the overview makes, so the line under the title costs no second request.
  const report = useQuery({
    queryKey: ["cost-report", cluster, "namespace", null],
    queryFn: () => api.costReport(cluster!, "namespace"),
    enabled: Boolean(cluster),
    staleTime: 30_000,
  });
  const r = report.data;

  return (
    <div className="flex flex-col gap-6 p-4 sm:p-6">
      <div className="flex flex-col gap-1">
        <h1 className="flex flex-wrap items-center gap-3 text-2xl font-semibold tracking-tight">
          Cluster Cost
          <Preview className="tracking-normal" />
        </h1>
        <p className="max-w-3xl text-sm text-muted">
          {r ? (
            <>
              Estimates from {resting(r.accuracy, r.prices_updated)}
              {r.metrics ? "" : ", by requests only"}. Not your cloud bill: discounts, commitments, network traffic and support are not in it.
            </>
          ) : (
            "Estimates from list prices or your own price sheet. Not your cloud bill."
          )}
        </p>
      </div>

      <nav ref={nav} className="flex gap-1 overflow-x-auto border-b border-border" aria-label="Cost views">
        {tabs.map(([key, label]) => (
          <button
            key={key}
            type="button"
            onClick={() => goToHash(key)}
            aria-current={tab === key ? "page" : undefined}
            className={`shrink-0 border-b-2 px-3 py-2 text-sm font-medium transition-colors ${
              tab === key ? "border-accent text-fg" : "border-transparent text-muted hover:text-fg"
            }`}
          >
            {label}
          </button>
        ))}
      </nav>

      {tab === "prices" && <PricesView />}
      {tab !== "prices" && !cluster && <EmptyState title="Choose a cluster" text="Cluster Cost prices the cluster in scope. Pick one in the bar above." />}
      {tab === "overview" && cluster && <OverviewView key={cluster} cluster={cluster} />}
      {tab === "savings" && cluster && <SavingsView key={cluster} cluster={cluster} />}
      {tab === "sleep" && cluster && <SleepView key={cluster} cluster={cluster} />}
      {tab === "autoscaling" && cluster && <AutoscalingView key={cluster} cluster={cluster} />}
      {tab === "gpus" && cluster && <GpuView key={cluster} cluster={cluster} />}
      {tab === "budgets" && cluster && <BudgetsView key={cluster} cluster={cluster} />}
      {tab === "rightsizing" && cluster && <RightSizingView key={cluster} cluster={cluster} />}
    </div>
  );
}

