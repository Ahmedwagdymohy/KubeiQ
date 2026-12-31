"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useRef, useState } from "react";

import { INPUT } from "@/components/cost/shared";
import { primaryButton, secondaryButton } from "@/components/settings/fields";
import { ErrorState, SkeletonRows } from "@/components/states";
import { useToast } from "@/components/toast";
import { useMe } from "@/hooks/use-me";
import { api, type CostPrices, type PriceSheet } from "@/lib/api";

type RateKey = "cpu_core_hour" | "memory_gb_hour" | "gpu_hour" | "storage_gb_month" | "load_balancer_hour";
const RATES: [RateKey, string, string][] = [
  ["cpu_core_hour", "One CPU core", "an hour"],
  ["memory_gb_hour", "One GB of memory", "an hour"],
  ["gpu_hour", "One GPU", "an hour"],
  ["storage_gb_month", "One GB of storage", "a month"],
  ["load_balancer_hour", "One load balancer", "an hour"],
];

const CLOUDS: Record<string, string> = { aws: "AWS", azure: "Azure", gcp: "Google Cloud" };

/** "name price" lines to a map; a line that is not one is reported, never dropped silently. */
function parseLines(text: string): Record<string, number> | string {
  const found: Record<string, number> = {};
  for (const line of text.split("\n")) {
    if (!line.trim()) continue;
    const [name, value, ...rest] = line.trim().split(/[\s=:,]+/);
    const price = Number(value);
    if (!name || rest.length || !value || !Number.isFinite(price) || price < 0) return `"${line.trim()}" is not a name and a price`;
    found[name] = price;
  }
  return found;
}

const toLines = (prices: Record<string, number>) =>
  Object.entries(prices)
    .map(([name, price]) => `${name} ${price}`)
    .join("\n");

function Form({ data, admin }: { data: CostPrices; admin: boolean }) {
  const queryClient = useQueryClient();
  const toast = useToast();
  const [sheet, setSheet] = useState<PriceSheet>(data.sheet);
  const [instances, setInstances] = useState(toLines(data.sheet.instances));
  const [classes, setClasses] = useState(toLines(data.sheet.storage_classes));
  const [problem, setProblem] = useState<string | null>(null);
  const file = useRef<HTMLInputElement>(null);
  const done = (next: CostPrices, text: string) => {
    queryClient.setQueryData(["cost-prices"], next);
    for (const key of ["cost-report", "cost-fleet", "cost-savings", "cost-rightsizing", "cost-budgets", "cost-gpu"]) void queryClient.invalidateQueries({ queryKey: [key] });
    toast(text);
  };
  const save = useMutation({
    mutationFn: (body: PriceSheet) => api.saveCostPrices(body),
    onSuccess: (next) => done(next, "Prices saved"),
  });
  const load = useMutation({ mutationFn: (f: File) => api.loadPriceTable(f), onSuccess: (next) => done(next, "Price table loaded") });
  const forget = useMutation({ mutationFn: api.forgetPriceTable, onSuccess: (next) => done(next, "Back to the shipped price table") });
  const set = <K extends keyof PriceSheet>(key: K, value: PriceSheet[K]) => setSheet((s) => ({ ...s, [key]: value }));
  const number = (key: keyof PriceSheet, label: string, unit: string, step = "any") => (
    <label key={key} className="flex flex-col gap-1 text-sm">
      <span className="font-medium text-muted">{label}</span>
      <span className="flex items-center gap-2">
        <input
          type="number"
          min={0}
          step={step}
          disabled={!admin}
          value={String(sheet[key])}
          onChange={(e) => set(key, Number(e.target.value) as never)}
          className={`${INPUT} w-32 tabular-nums`}
        />
        <span className="text-subtle">{unit}</span>
      </span>
    </label>
  );
  const submit = () => {
    const a = parseLines(instances);
    const b = parseLines(classes);
    if (typeof a === "string" || typeof b === "string") return setProblem(typeof a === "string" ? a : (b as string));
    setProblem(null);
    save.mutate({ ...sheet, currency: sheet.currency.trim().toUpperCase(), instances: a, storage_classes: b });
  };
  const t = data.table;

  return (
    <div className="flex max-w-3xl flex-col gap-8">
      <section className="flex flex-col gap-3">
        <h2 className="font-semibold">How Nodes Are Priced</h2>
        <div role="radiogroup" aria-label="How nodes are priced" className="flex flex-col gap-2">
          {(
            [
              ["auto", "Public list prices", "A node whose instance type and region are known gets its on-demand list price. Any other node gets the rates below."],
              ["custom", "Only my prices", "Every node is priced by the rates below. For your own hardware, or prices you negotiated."],
            ] as const
          ).map(([mode, title, text]) => (
            <label key={mode} className={`flex cursor-pointer gap-3 rounded-lg border p-3 ${sheet.mode === mode ? "border-accent" : "border-border"}`}>
              <input type="radio" name="mode" className="mt-1" disabled={!admin} checked={sheet.mode === mode} onChange={() => set("mode", mode)} />
              <span className="flex flex-col gap-0.5">
                <span className="text-sm font-medium">{title}</span>
                <span className="text-sm text-muted">{text}</span>
              </span>
            </label>
          ))}
        </div>
        <label className={`flex gap-3 rounded-lg border border-border p-3 ${sheet.mode === "custom" ? "opacity-60" : "cursor-pointer"}`}>
          <input
            type="checkbox"
            className="mt-1"
            disabled={!admin || sheet.mode === "custom"}
            checked={sheet.opencost && sheet.mode !== "custom"}
            onChange={(e) => set("opencost", e.target.checked)}
          />
          <span className="flex flex-col gap-0.5">
            <span className="text-sm font-medium">Use the OpenCost in the cluster</span>
            <span className="text-sm text-muted">
              Where a cluster runs OpenCost, KubeiQ takes node and disk prices from it. Nothing is installed and nothing changes in a cluster without it.
            </span>
          </span>
        </label>
      </section>

      <section className="flex flex-col gap-3">
        <h2 className="font-semibold">Rates</h2>
        <p className="text-sm text-muted">
          They start at OpenCost&apos;s default rates. They also decide how one node price is split between its CPU, memory and GPUs.
        </p>
        <div className="grid gap-4 sm:grid-cols-2">
          {RATES.map(([key, label, unit]) => number(key, label, `${sheet.currency} ${unit}`))}
        </div>
      </section>

      <section className="flex flex-col gap-3">
        <h2 className="font-semibold">Currency and Discounts</h2>
        <div className="grid gap-4 sm:grid-cols-2">
          <label className="flex flex-col gap-1 text-sm">
            <span className="font-medium text-muted">Currency</span>
            <input disabled={!admin} value={sheet.currency} maxLength={3} onChange={(e) => set("currency", e.target.value)} className={`${INPUT} w-32 uppercase`} />
          </label>
          {number("usd_rate", "One US dollar is", sheet.currency)}
          {number("discount", "Your discount on list prices", "percent")}
          {number("spot_discount", "Spot nodes cost less by", "percent")}
        </div>
        <p className="text-sm text-subtle">List prices are in US dollars. Spot prices move all the time, so KubeiQ takes this share off the list price.</p>
      </section>

      <section className="flex flex-col gap-3">
        <h2 className="font-semibold">Prices of Your Own</h2>
        <div className="grid gap-4 sm:grid-cols-2">
          <label className="flex flex-col gap-1 text-sm">
            <span className="font-medium text-muted">Instance types, {sheet.currency} an hour</span>
            <textarea
              disabled={!admin}
              rows={4}
              value={instances}
              onChange={(e) => setInstances(e.target.value)}
              placeholder={"m5.xlarge 0.17\nworker-large 0.42"}
              className="rounded-lg border border-control bg-bg px-3 py-2 font-mono text-[13px]"
            />
          </label>
          <label className="flex flex-col gap-1 text-sm">
            <span className="font-medium text-muted">Storage classes, {sheet.currency} per GB a month</span>
            <textarea
              disabled={!admin}
              rows={4}
              value={classes}
              onChange={(e) => setClasses(e.target.value)}
              placeholder={"gp3 0.08\nfast-ssd 0.17"}
              className="rounded-lg border border-control bg-bg px-3 py-2 font-mono text-[13px]"
            />
          </label>
        </div>
        <p className="text-sm text-subtle">One per line: a name and a price. A node whose instance type is listed here always gets this price.</p>
      </section>

      {admin ? (
        <div className="flex flex-wrap items-center gap-3">
          <button type="button" onClick={submit} disabled={save.isPending} className={primaryButton}>
            Save Prices
          </button>
          {(problem || save.error) && <span className="text-sm text-danger">{problem ?? save.error?.message}</span>}
        </div>
      ) : (
        <p className="text-sm text-subtle">Only admins change prices.</p>
      )}

      <section className="flex flex-col gap-3 border-t border-border pt-6">
        <h2 className="font-semibold">Public Price Table</h2>
        <p className="text-sm text-muted">
          {t.prices.toLocaleString()} on-demand prices read on {t.updated}:{" "}
          {Object.entries(t.providers)
            .map(([name, regions]) => `${CLOUDS[name] ?? name} (${regions} regions)`)
            .join(", ")}
          . {t.loaded ? "An admin loaded this table." : "It came with this version of KubeiQ."} KubeiQ never downloads prices by itself.
        </p>
        {admin && (
          <div className="flex flex-wrap items-center gap-3">
            <input
              ref={file}
              type="file"
              accept=".json,.gz,application/json,application/gzip"
              className="hidden"
              onChange={(e) => {
                const chosen = e.target.files?.[0];
                if (chosen) load.mutate(chosen);
                e.target.value = "";
              }}
            />
            <button type="button" onClick={() => file.current?.click()} disabled={load.isPending} className={secondaryButton}>
              Load a Newer Table
            </button>
            {t.loaded && (
              <button type="button" onClick={() => forget.mutate()} disabled={forget.isPending} className={secondaryButton}>
                Use the Shipped Table
              </button>
            )}
            {(load.error || forget.error) && <span className="text-sm text-danger">{(load.error ?? forget.error)?.message}</span>}
          </div>
        )}
      </section>
    </div>
  );
}

export function PricesView() {
  const admin = useMe().data?.role === "admin";
  const prices = useQuery({ queryKey: ["cost-prices"], queryFn: api.costPrices });
  if (prices.isPending) return <SkeletonRows rows={8} />;
  if (prices.error) return <ErrorState title="Prices did not load" error={prices.error} onRetry={() => prices.refetch()} />;
  return <Form key={JSON.stringify(prices.data.sheet)} data={prices.data} admin={admin} />;
}
