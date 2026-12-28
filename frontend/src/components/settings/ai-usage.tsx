"use client";

import { useQuery } from "@tanstack/react-query";
import { useState } from "react";

import { control, QueryState } from "@/components/settings/fields";
import { ProductLink } from "@/components/shared/product-link";
import { TimeAgo } from "@/components/ui";
import { api, type Used } from "@/lib/api";

const TASK: Record<string, string> = {
  investigation: "Investigations",
  watch: "Watch",
  chat: "Chat and assistant",
  security_fix: "Security fixes",
  logs: "Log analysis",
  security_summary: "Security summary",
  alert: "Sentences in alerts",
  runtime_alert: "Runtime alerts",
  test: "Connection tests",
};

const count = (n: number) => n.toLocaleString();
const money = (n: number) => (n > 0 && n < 0.01 ? "under $0.01" : `$${n.toFixed(2)}`);

/** Never a guess: tokens of a model whose price KubeiQ does not know are said to be missing. */
function cost(u: Pick<Used, "cost" | "tokens" | "unpriced_tokens">): string {
  if (u.unpriced_tokens === 0) return money(u.cost);
  return u.unpriced_tokens >= u.tokens ? "Price not known" : `${money(u.cost)} and more`;
}

/** What the AI work used: per day, per connection, per kind of work and per investigation. */
export function AIUsagePanel() {
  const [days, setDays] = useState(7);
  const usage = useQuery({ queryKey: ["settings", "ai-usage", days], queryFn: () => api.aiUsage(days) });
  const data = usage.data;
  const unpriced = data?.days.some((d) => d.unpriced_tokens > 0);
  return (
    <div className="flex flex-col gap-5 border-t border-border pt-6">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <h2 className="text-sm font-medium">Usage</h2>
        <select aria-label="Period" className={control} value={days} onChange={(e) => setDays(Number(e.target.value))}>
          <option value={7}>Last 7 days</option>
          <option value={30}>Last 30 days</option>
          <option value={90}>Last 90 days</option>
        </select>
      </div>
      <QueryState query={usage} rows={4} title="The usage did not load" />
      {data && (
        <>
          <p className="text-sm text-muted">
            Today (UTC): <span className="font-medium text-fg">{count(data.today.tokens)} tokens</span>
            {data.today.tokens > 0 && `, ${cost(data.today).replace("Price", "price")}`}
          </p>
          {data.days.length === 0 ? (
            <p className="text-sm text-subtle">No AI work in this period</p>
          ) : (
            <>
              <Table title="By connection" rows={data.connections.map((c) => ({ key: `${c.id}/${c.model}`, name: c.name, detail: c.model, note: c.fallbacks > 0 ? `${count(c.fallbacks)} for a model that did not answer` : undefined, used: c }))} />
              <Table title="By kind of work" rows={data.tasks.map((t) => ({ key: t.task, name: TASK[t.task] ?? t.task, used: t }))} />
              <Table title="By day" rows={data.days.map((d) => ({ key: d.day, name: d.day, used: d }))} />
            </>
          )}
          {data.investigations.length > 0 && (
            <div className="flex flex-col gap-2">
              <h3 className="text-[13px] text-subtle">Latest investigations</h3>
              <ul className="flex flex-col divide-y divide-border text-sm">
                {data.investigations.map((i) => (
                  <li key={i.id} className="flex items-baseline justify-between gap-4 py-2">
                    <span className="flex min-w-0 flex-col gap-0.5">
                      <ProductLink plain="truncate font-medium" href={`/doctor?id=${i.id}`} className="truncate font-medium hover:text-accent">
                        {i.namespace ?? "All namespaces"}
                      </ProductLink>
                      <span className="break-all text-[13px] text-subtle">
                        <TimeAgo value={i.created_at} />
                        {i.model && ` · ${i.model}`}
                      </span>
                    </span>
                    <span className="flex shrink-0 flex-col items-end tabular-nums">
                      {count(i.tokens)} tokens
                      <span className="text-[13px] text-subtle">{i.cost === null ? "Price not known" : money(i.cost)}</span>
                    </span>
                  </li>
                ))}
              </ul>
            </div>
          )}
          {data.days.length > 0 && (
            <p className="text-[13px] text-subtle">
              Costs are estimates from public list prices, in US dollars
              {unpriced && ". The price of a model behind a proxy, a custom endpoint or an Azure deployment is not known, and KubeiQ does not guess it"}
            </p>
          )}
        </>
      )}
    </div>
  );
}

type Row = { key: string; name: string; detail?: string; note?: string; used: Used };

function Table({ title, rows }: { title: string; rows: Row[] }) {
  return (
    <table className="w-full table-fixed text-sm">
      <thead>
        <tr className="border-b border-border text-[13px] text-subtle">
          <th className="py-1.5 text-left font-normal">{title}</th>
          <th className="w-24 py-1.5 text-right font-normal">Tokens</th>
          <th className="w-32 py-1.5 text-right font-normal">Cost</th>
        </tr>
      </thead>
      <tbody className="divide-y divide-border">
        {rows.map((r) => (
          <tr key={r.key} className="align-top">
            <td className="py-2 pr-3">
              <span className="block break-words">{r.name}</span>
              {r.detail && <span className="block break-all text-[13px] text-subtle">{r.detail}</span>}
              {r.note && <span className="block text-[13px] text-subtle">{r.note}</span>}
            </td>
            <td className="py-2 text-right tabular-nums">{count(r.used.tokens)}</td>
            <td className="py-2 text-right tabular-nums text-muted">{cost(r.used)}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}
