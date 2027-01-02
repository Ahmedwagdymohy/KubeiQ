"use client";

import { useQuery } from "@tanstack/react-query";
import type { ReactNode } from "react";

import { api } from "@/lib/api";

/** Use of a plan limit, as a bar at the true ratio with both ends labelled. No bar without a limit. */
export function PlanUsage({
  used,
  max,
  plan,
  noun,
}: {
  used: number;
  max: number | null;
  plan: string;
  noun: [singular: string, plural: string];
}) {
  if (max === null)
    return (
      <span className="text-fg">
        {used} {used === 1 ? noun[0] : noun[1]}, unlimited on the {plan} plan
      </span>
    );
  return (
    <div className="flex flex-col gap-2">
      <span className="text-fg">
        {used} of {max} {max === 1 ? noun[0] : noun[1]} on the {plan} plan
      </span>
      <span className="block h-1.5 w-full overflow-hidden rounded-full bg-surface-2">
        <span
          className={`block h-full rounded-full ${used > max ? "bg-warning" : "bg-accent"}`}
          style={{ width: `${Math.min(100, (used / Math.max(1, max)) * 100)}%` }}
        />
      </span>
      <span className="flex justify-between text-xs tabular-nums text-subtle">
        <span>0</span>
        <span>{max}</span>
      </span>
    </div>
  );
}

/**
 * The way to more projects or clusters, said once and quietly where the limit is. Without a
 * license `url` is the pricing page; with one, also after it ended, it is empty and the way is a
 * new license key.
 */
export function MoreRoom({ url }: { url: string }) {
  if (!url)
    return (
      <p className="text-sm text-muted">
        A larger or renewed license raises this.{" "}
        <a href="/settings#license" className="font-medium text-accent hover:underline">
          Open License
        </a>
      </p>
    );
  return (
    <p className="text-sm text-muted">
      Pro includes more projects and clusters.{" "}
      <a href={url} target="_blank" rel="noreferrer" className="font-medium text-accent hover:underline">
        See Plans
      </a>
    </p>
  );
}

export const usePlans = () => useQuery({ queryKey: ["plans"], queryFn: api.plans, staleTime: Infinity });

/**
 * Where a paid feature would be: one line that names the plan it belongs to, and the way to the
 * prices. Never a dialog, a badge or a second reminder. The plan's name comes from the same list
 * the server checks (`GET /plans`).
 */
export function PlanNote({ flag, children, className = "text-sm text-muted" }: { flag: string; children: ReactNode; className?: string }) {
  const plans = usePlans();
  const plan = plans.data?.plans.find((p) => p.features.some((f) => f.flag === flag));
  if (!plans.data) return null;
  return (
    <p className={className}>
      {children} part of {plan ? plan.name : "a paid plan"}.{" "}
      <a href={plans.data.pricing_url} target="_blank" rel="noreferrer" className="font-medium text-accent hover:underline">
        See Plans
      </a>
    </p>
  );
}
