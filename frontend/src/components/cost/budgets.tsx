"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import Link from "next/link";
import { useState, type FormEvent } from "react";

import { INPUT, money } from "@/components/cost/shared";
import { primaryButton, secondaryButton } from "@/components/settings/fields";
import { EmptyState, ErrorState, SkeletonRows } from "@/components/states";
import { useToast } from "@/components/toast";
import { useMe } from "@/hooks/use-me";
import { api, type CostAlertSettings, type CostBudget } from "@/lib/api";

const STATE: Record<CostBudget["state"], [string, string, string]> = {
  ok: ["Within budget", "text-healthy", "bg-accent"],
  near: ["Nearly used", "text-warning", "bg-warning"],
  forecast: ["On course to go over", "text-warning", "bg-warning"],
  over: ["Over budget", "text-danger", "bg-danger"],
  unknown: ["Cannot be compared", "text-muted", "bg-accent"],
};
const DAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"];

/** Spent so far as a bar, with a mark where the month is heading. Both figures are written out. */
function Standing({ b }: { b: CostBudget }) {
  const top = Math.max(b.monthly, b.forecast, b.spent) || 1;
  const [label, tone, fill] = STATE[b.state];
  if (b.state === "unknown") {
    return (
      <div className="flex flex-col gap-2">
        <div className="flex flex-wrap items-baseline justify-between gap-x-4 gap-y-1">
          <span className="text-lg font-semibold tabular-nums">{money(b.monthly, b.currency)} a month</span>
          <span className={`text-sm font-medium ${tone}`}>{label}</span>
        </div>
        <p className="text-sm text-muted">
          This budget is in {b.currency} and the price sheet is now in {b.sheet_currency}. KubeiQ does not convert money, so it compares nothing and sends no message for it. Remove it and set it
          again in {b.sheet_currency}.
        </p>
      </div>
    );
  }
  return (
    <div className="flex flex-col gap-2">
      <div className="flex flex-wrap items-baseline justify-between gap-x-4 gap-y-1">
        <span className="tabular-nums">
          <span className="text-lg font-semibold">{money(b.spent, b.currency)}</span>
          <span className="text-muted"> of {money(b.monthly, b.currency)} this month</span>
        </span>
        <span className={`text-sm font-medium ${tone}`}>{label}</span>
      </div>
      <div className="relative h-2 rounded-full bg-surface-2" role="img" aria-label={`${Math.round((100 * b.spent) / b.monthly)}% of the budget spent`}>
        <span className={`absolute inset-y-0 left-0 rounded-full ${fill}`} style={{ width: `${Math.min(100, (100 * b.spent) / top)}%` }} />
        <span className="absolute -inset-y-1 w-0.5 rounded bg-fg/70" style={{ left: `${Math.min(100, (100 * b.monthly) / top)}%` }} title="The budget" />
      </div>
      <p className="text-sm text-muted">
        The month ends at about <span className="font-medium text-fg">{money(b.forecast, b.currency)}</span> if it keeps costing what it costs now.
        {b.seen_days < b.elapsed_days - 1.5 &&
          ` KubeiQ measured ${b.seen_days < 1.5 ? "about a day or less" : `${Math.round(b.seen_days)} days`} of this month; the rest is estimated at today's rate.`}
      </p>
    </div>
  );
}

function Add({ cluster, onDone }: { cluster: string; onDone: () => void }) {
  const queryClient = useQueryClient();
  const toast = useToast();
  const namespaces = useQuery({ queryKey: ["namespaces", cluster], queryFn: () => api.namespaces(cluster), staleTime: 60_000 });
  const [name, setName] = useState("");
  const [namespace, setNamespace] = useState("");
  const [monthly, setMonthly] = useState("");
  const add = useMutation({
    mutationFn: () => api.addCostBudget({ name: name.trim(), cluster_id: cluster, namespace: namespace || null, monthly: Number(monthly) }),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ["cost-budgets", cluster] });
      toast("Budget added");
      onDone();
    },
  });
  const ready = name.trim().length > 0 && Number(monthly) > 0;
  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (ready) add.mutate();
  };
  return (
    <form onSubmit={submit} className="flex flex-col gap-4 rounded-lg border border-border p-4">
      <div className="grid gap-4 sm:grid-cols-3">
        <label className="flex flex-col gap-1.5 text-sm">
          <span className="font-medium">Name</span>
          <input autoFocus value={name} maxLength={80} onChange={(e) => setName(e.target.value)} placeholder="Shop team" className={INPUT} />
        </label>
        <label className="flex flex-col gap-1.5 text-sm">
          <span className="font-medium">For</span>
          <select value={namespace} onChange={(e) => setNamespace(e.target.value)} className={INPUT}>
            <option value="">The whole cluster</option>
            {(namespaces.data ?? []).map((n) => (
              <option key={n} value={n}>
                Namespace {n}
              </option>
            ))}
          </select>
        </label>
        <label className="flex flex-col gap-1.5 text-sm">
          <span className="font-medium">A month</span>
          <input value={monthly} inputMode="decimal" onChange={(e) => setMonthly(e.target.value.replace(/[^0-9.]/g, ""))} placeholder="500" className={`${INPUT} tabular-nums`} />
        </label>
      </div>
      <div className="flex flex-wrap items-center gap-3">
        <button type="submit" disabled={!ready || add.isPending} className={primaryButton}>
          Add Budget
        </button>
        <button type="button" onClick={onDone} className={secondaryButton}>
          Cancel
        </button>
        {add.error && <span className="text-sm text-danger">{add.error.message}</span>}
      </div>
    </form>
  );
}

function Alerts({ data, admin }: { data: CostAlertSettings; admin: boolean }) {
  const queryClient = useQueryClient();
  const toast = useToast();
  const [value, setValue] = useState(data);
  const save = useMutation({
    mutationFn: () => api.saveCostAlerts(value),
    onSuccess: (next) => {
      queryClient.setQueryData(["cost-alerts"], next);
      toast("Alerts saved");
    },
  });
  const changed = JSON.stringify(value) !== JSON.stringify(data);
  const num = (key: "anomaly_percent" | "anomaly_min_daily", most: number, label: string) => (
    <input
      aria-label={label}
      disabled={!admin}
      value={String(value[key])}
      inputMode="decimal"
      onChange={(e) => setValue({ ...value, [key]: Math.min(most, Number(e.target.value.replace(/[^0-9.]/g, "")) || 0) })}
      className={`${INPUT} w-20 tabular-nums`}
    />
  );
  return (
    <section className="flex max-w-3xl flex-col gap-4">
      <div className="flex flex-col gap-1">
        <h2 className="font-semibold">Alerts</h2>
        <p className="text-sm text-muted">
          Budget, anomaly and digest messages go to your notification channels.{" "}
          {admin ? (
            <>
              Choose which of the three to send, and where, in{" "}
              <Link href="/settings#notifications" className="font-medium text-accent hover:underline">
                Settings, Notifications
              </Link>
              .
            </>
          ) : (
            "An admin chooses which are sent, and where."
          )}
        </p>
      </div>
      <div className="flex flex-col gap-3 text-sm">
        <p className="leading-10">
          An anomaly is a day that costs at least{" "}
          <span className="whitespace-nowrap">{num("anomaly_percent", 1000, "Percent above the average day")} %</span> more than the average day of the last week, and at
          least <span className="whitespace-nowrap">{num("anomaly_min_daily", 1_000_000, "Money above the average day")} more</span> in money
        </p>
        <div className="flex flex-wrap items-center gap-2">
          <span>The weekly digest goes out on</span>
          <select aria-label="Day of the weekly digest" disabled={!admin} value={value.digest_weekday} onChange={(e) => setValue({ ...value, digest_weekday: Number(e.target.value) })} className={INPUT}>
            {DAYS.map((day, i) => (
              <option key={day} value={i}>
                {day}
              </option>
            ))}
          </select>
          <span>at</span>
          <select aria-label="Hour of the weekly digest" disabled={!admin} value={value.digest_hour} onChange={(e) => setValue({ ...value, digest_hour: Number(e.target.value) })} className={INPUT}>
            {Array.from({ length: 24 }, (_, h) => (
              <option key={h} value={h}>
                {String(h).padStart(2, "0")}:00 UTC
              </option>
            ))}
          </select>
        </div>
      </div>
      {admin && (
        <div className="flex items-center gap-3">
          <button type="button" disabled={!changed || save.isPending || value.anomaly_percent < 5} onClick={() => save.mutate()} className={secondaryButton}>
            Save Alerts
          </button>
          {value.anomaly_percent < 5 && <span className="text-sm text-danger">At least 5%</span>}
          {save.error && <span className="text-sm text-danger">{save.error.message}</span>}
        </div>
      )}
    </section>
  );
}

/** Monthly budgets for the cluster or a namespace, where each stands, and when KubeiQ speaks up. */
export function BudgetsView({ cluster }: { cluster: string }) {
  const queryClient = useQueryClient();
  const toast = useToast();
  const admin = useMe().data?.role === "admin";
  const [adding, setAdding] = useState(false);
  const budgets = useQuery({ queryKey: ["cost-budgets", cluster], queryFn: () => api.costBudgets(cluster), staleTime: 30_000 });
  const alerts = useQuery({ queryKey: ["cost-alerts"], queryFn: api.costAlerts });
  const remove = useMutation({
    mutationFn: (id: string) => api.removeCostBudget(id),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ["cost-budgets", cluster] });
      toast("Budget removed");
    },
  });
  if (budgets.isPending) return <SkeletonRows rows={6} />;
  if (budgets.isError) return <ErrorState title="Budgets did not load" error={budgets.error} onRetry={() => budgets.refetch()} />;
  const list = budgets.data;
  return (
    <div className="flex flex-col gap-10">
      <section className="flex flex-col gap-4">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <p className="max-w-2xl text-sm text-muted">A budget is a monthly amount for this cluster or one of its namespaces. KubeiQ adds up each day it sees and says when a budget is nearly used, heading over, or over.</p>
          {admin && !adding && list.length > 0 && (
            <button type="button" onClick={() => setAdding(true)} className={primaryButton}>
              Add Budget
            </button>
          )}
        </div>
        {adding && <Add cluster={cluster} onDone={() => setAdding(false)} />}
        {list.length === 0 && !adding ? (
          <EmptyState
            title="No Budgets Yet"
            text={admin ? "Set a monthly amount for the cluster or a namespace, and hear about it before the month is over." : "An admin can set a monthly amount for the cluster or a namespace."}
            action={
              admin ? (
                <button type="button" onClick={() => setAdding(true)} className={primaryButton}>
                  Add Budget
                </button>
              ) : undefined
            }
          />
        ) : (
          <ul className="grid gap-4 lg:grid-cols-2">
            {list.map((b) => (
              <li key={b.id} className="flex flex-col gap-4 rounded-lg border border-border p-4">
                <div className="flex items-start justify-between gap-3">
                  <span className="flex flex-col gap-0.5">
                    <span className="font-semibold">{b.name}</span>
                    <span className="text-xs text-subtle">{b.namespace ? `Namespace ${b.namespace}` : "The whole cluster"}</span>
                  </span>
                  {admin && (
                    <button type="button" disabled={remove.isPending} onClick={() => remove.mutate(b.id)} className="text-sm font-medium text-muted hover:text-danger">
                      Remove
                    </button>
                  )}
                </div>
                <Standing b={b} />
              </li>
            ))}
          </ul>
        )}
        {remove.error && <span className="text-sm text-danger">{remove.error.message}</span>}
      </section>
      {alerts.data && <Alerts key={JSON.stringify(alerts.data)} data={alerts.data} admin={admin} />}
    </div>
  );
}
