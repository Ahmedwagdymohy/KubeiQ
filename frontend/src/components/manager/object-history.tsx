"use client";

import { useQuery } from "@tanstack/react-query";
import { useState } from "react";

import { control } from "@/components/settings/fields";
import { EmptyState, ErrorState, SkeletonRows } from "@/components/states";
import { api, type MetricHistory, type MetricMeasure, type MetricSeries } from "@/lib/api";

const MEASURES: [MetricMeasure, string][] = [
  ["cpu", "CPU"],
  ["memory", "Memory"],
  ["throttling", "CPU throttling"],
  ["restarts", "Restarts"],
  ["network_errors", "Network errors"],
];
const RANGES: [number, string][] = [
  [60, "1 hour"],
  [360, "6 hours"],
  [1440, "1 day"],
  [10080, "7 days"],
  [43200, "30 days"],
];
const SHOWN = 8;

function format(what: MetricMeasure, value: number): string {
  if (what === "memory") return value >= 1024 ** 3 ? `${(value / 1024 ** 3).toFixed(2)} GiB` : `${Math.round(value / 1024 ** 2)} MiB`;
  if (what === "throttling") return `${Math.round(value * 100)}%`;
  if (what === "cpu") return value >= 1 ? `${value.toFixed(2)} cores` : `${Math.round(value * 1000)}m`;
  if (what === "restarts") return String(Math.round(value));
  return `${value.toFixed(2)}/s`;
}

const nameOf = (s: MetricSeries) => [s.labels.pod, s.labels.container].filter(Boolean).join(" · ") || "All";
const peak = (s: MetricSeries) => s.points.reduce((m, [, v]) => Math.max(m, v), 0);

/** History of one measure for a pod or a workload's pods, from the cluster's metrics source. */
export function ObjectHistory({ cluster, namespace, name, isPod }: { cluster: string; namespace: string; name: string; isPod: boolean }) {
  const [what, setWhat] = useState<MetricMeasure>("cpu");
  const [minutes, setMinutes] = useState(60);
  const history = useQuery({
    queryKey: ["metrics", "history", cluster, namespace, name, isPod, what, minutes],
    queryFn: () => api.metricHistory(cluster, { namespace, pod: name, owner: isPod ? "pod" : "workload", what, minutes }),
    refetchInterval: 60_000,
  });
  return (
    <div className="flex flex-col gap-5 p-6">
      <div className="flex flex-wrap items-center gap-2">
        <select aria-label="Measure" className={control} value={what} onChange={(e) => setWhat(e.target.value as MetricMeasure)}>
          {MEASURES.map(([id, label]) => (
            <option key={id} value={id}>
              {label}
            </option>
          ))}
        </select>
        <select aria-label="Time range" className={control} value={minutes} onChange={(e) => setMinutes(Number(e.target.value))}>
          {RANGES.map(([value, label]) => (
            <option key={value} value={value}>
              Last {label}
            </option>
          ))}
        </select>
      </div>
      {history.isPending && <SkeletonRows rows={6} />}
      {history.error && <ErrorState title="The history did not load" error={history.error} onRetry={() => history.refetch()} />}
      {history.data && <HistoryChart history={history.data} />}
    </div>
  );
}

function HistoryChart({ history }: { history: MetricHistory }) {
  const [hover, setHover] = useState<number | null>(null);
  const series = history.series
    .filter((s) => s.points.length > 1)
    .sort((a, b) => peak(b) - peak(a))
    .slice(0, SHOWN);
  if (series.length === 0)
    return <EmptyState title="No data for this time" text="The metrics source has nothing for these pods in this range" />;

  const width = 600;
  const height = 180;
  const start = Math.min(...series.map((s) => s.points[0][0]));
  const end = Math.max(...series.map((s) => s.points[s.points.length - 1][0]));
  const top = Math.max(...series.map(peak)) * 1.1 || 1;
  const x = (t: number) => ((t - start) / Math.max(end - start, 1)) * width;
  const y = (v: number) => height - 1 - (v / top) * (height - 6);
  const path = (s: MetricSeries) => s.points.map(([t, v], i) => `${i ? "L" : "M"}${x(t).toFixed(1)},${y(v).toFixed(1)}`).join("");
  const at = hover === null ? null : start + (hover / width) * (end - start);
  const near = (s: MetricSeries) => (at === null ? null : s.points.reduce((a, b) => (Math.abs(b[0] - at) < Math.abs(a[0] - at) ? b : a)));
  const days = end - start > 36 * 3600;
  const time = (t: number) =>
    new Date(t * 1000).toLocaleString([], days ? { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" } : { hour: "2-digit", minute: "2-digit" });

  return (
    <div className="flex flex-col gap-4">
      <div>
        <div className="mb-1 flex justify-between text-xs tabular-nums text-subtle">
          <span>{format(history.what, top)}</span>
          <span>{at === null ? "" : time(at)}</span>
        </div>
        <svg
          viewBox={`0 0 ${width} ${height}`}
          preserveAspectRatio="none"
          role="img"
          aria-label={`${history.unit}, ${series.length} series`}
          className="block h-44 w-full overflow-visible"
          onMouseMove={(e) => {
            const box = e.currentTarget.getBoundingClientRect();
            setHover(((e.clientX - box.left) / box.width) * width);
          }}
          onMouseLeave={() => setHover(null)}
        >
          <line x1="0" x2={width} y1={height - 1} y2={height - 1} stroke="var(--border)" strokeWidth="1" vectorEffect="non-scaling-stroke" />
          <line x1="0" x2={width} y1={y(top)} y2={y(top)} stroke="var(--border)" strokeWidth="1" strokeDasharray="3 4" vectorEffect="non-scaling-stroke" />
          {/* The busiest series is the one in colour; the rest stay quiet behind it. */}
          {series
            .map((s, i) => (
              <path
                key={nameOf(s) + i}
                d={path(s)}
                fill="none"
                stroke={i === 0 ? "var(--accent)" : "var(--text-subtle)"}
                strokeOpacity={i === 0 ? 1 : 0.55}
                strokeWidth={i === 0 ? 2 : 1.25}
                strokeLinejoin="round"
                vectorEffect="non-scaling-stroke"
              />
            ))
            .reverse()}
          {hover !== null && <line x1={hover} x2={hover} y1="0" y2={height} stroke="var(--text-subtle)" strokeWidth="1" vectorEffect="non-scaling-stroke" />}
          <rect x="0" y="0" width={width} height={height} fill="transparent" />
        </svg>
        <div className="mt-1 flex justify-between text-xs tabular-nums text-subtle">
          <span>{time(start)}</span>
          <span>{time(end)}</span>
        </div>
      </div>
      <ul className="flex flex-col divide-y divide-border text-sm">
        {series.map((s, i) => {
          const point = near(s) ?? s.points[s.points.length - 1];
          return (
            <li key={nameOf(s) + i} className="flex items-center gap-3 py-2">
              <span aria-hidden className={`h-0.5 w-4 shrink-0 rounded ${i === 0 ? "bg-accent" : "bg-subtle"}`} />
              <span className="min-w-0 flex-1 truncate font-mono text-[13px]">{nameOf(s)}</span>
              <span className="tabular-nums text-muted">{format(history.what, point[1])}</span>
            </li>
          );
        })}
      </ul>
      {(history.truncated || history.series.length > series.length) && (
        <p className="text-[13px] text-subtle">Showing the {series.length} busiest. Open one pod to see only its own</p>
      )}
      <p className="text-[13px] text-subtle">{history.unit}</p>
    </div>
  );
}
