"use client";

import { keepPreviousData, useQuery, useQueryClient, type QueryKey } from "@tanstack/react-query";
import { memo, useEffect, useMemo, useRef, useState, type ReactNode } from "react";

import { SparkleIcon } from "@/components/icons";
import { LogAnalysisPanel } from "@/components/manager/log-analysis";
import { levelClass, toolButton } from "@/components/manager/log-lines";
import { TailLogs } from "@/components/manager/tail-logs";
import { control, Switch } from "@/components/settings/fields";
import { EmptyState, ErrorState, SkeletonRows } from "@/components/states";
import { useToast } from "@/components/toast";
import { Spinner } from "@/components/ui";
import { useAccess } from "@/hooks/use-access";
import { api, type KindInfo, type PodLogs } from "@/lib/api";
import { HISTORY_RANGES, KIND_NAMES, logSources, type HistoryRange } from "@/lib/log-sources";

const POLL_MS = 3_000;
/** Lines kept in the page while following; the oldest go first. */
const KEEP = 5_000;
const TRIM_TO = 4_000;
/** The most lines one refresh brings (the server's cap). */
const STEP = 2_000;
/** A line's height (text-xs, leading-5), for drawing only the lines on screen. */
const ROW = 20;
const OVERSCAN = 30;
/** With wrapping on, lines differ in height: the newest this many are drawn, more on request. */
const WINDOW = 500;

function splitStamp(line: string): [Date | null, string] {
  const space = line.indexOf(" ");
  const stamp = new Date(line.slice(0, space));
  return Number.isNaN(stamp.getTime()) ? [null, line] : [stamp, line.slice(space + 1)];
}

const STAMP = /^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(\.\d{1,9})?(Z|[+-]\d\d:\d\d)$/;

/** The timestamp a line starts with, exactly as Kubernetes wrote it (the server matches on it). */
function stampOf(line: string | undefined): string | null {
  if (!line) return null;
  const stamp = line.slice(0, line.indexOf(" "));
  return STAMP.test(stamp) ? stamp : null;
}

const LogRow = memo(function LogRow({ line, index, wrap, stamps, mark }: { line: string; index: number; wrap: boolean; stamps: boolean; mark: "current" | "match" | "" }) {
  const [stamp, rest] = splitStamp(line);
  return (
    <div
      data-line={index}
      className={`px-4 ${wrap ? "whitespace-pre-wrap break-words [contain-intrinsic-size:auto_1.25rem] [content-visibility:auto]" : "h-5 whitespace-pre"} ${levelClass(rest)} ${
        mark === "current" ? "bg-terminal-fg/15" : mark === "match" ? "bg-terminal-fg/[0.06]" : ""
      }`}
    >
      {stamps && stamp && <span className="mr-3 select-none text-terminal-fg/40">{stamp.toLocaleTimeString()}</span>}
      {rest}
    </div>
  );
});

/**
 * A pod's logs: follow or pause (new lines wait in a buffer), search with next and previous,
 * wrap, timestamps, colour by level, copy and download. When a log source covers the cluster,
 * a range (the last hour to the last 7 days) shows what the store kept instead.
 *
 * The first read is the last N lines; after that only the lines written since the last one shown
 * are fetched and appended. Only the lines on screen are drawn: by position when lines are one
 * row high, and the newest few hundred (more on request) when wrapping makes heights differ.
 */
export function PodLogsView({
  cluster,
  namespace,
  pod,
  picker,
}: {
  cluster: string;
  namespace: string;
  pod: string;
  /** Shown first in the controls row, e.g. the pod picker of a workload. */
  picker?: ReactNode;
}) {
  const toast = useToast();
  const queryClient = useQueryClient();
  const [container, setContainer] = useState<string | undefined>();
  const [tail, setTail] = useState(500);
  const [previous, setPrevious] = useState(false);
  // "" follows the pod; a range reads what the cluster's log source kept.
  const [range, setRange] = useState<HistoryRange | "">("");
  const [paused, setPaused] = useState<string[] | null>(null);
  const [wrap, setWrap] = useState(true);
  const [stamps, setStamps] = useState(true);
  const [search, setSearch] = useState("");
  const [hit, setHit] = useState(0);
  const [analyzing, setAnalyzing] = useState(false);
  const [focus, setFocus] = useState(-1);
  const [stalled, setStalled] = useState(false);
  const [view, setView] = useState({ top: 0, height: 1000 });
  const [limit, setLimit] = useState(WINDOW);
  const box = useRef<HTMLDivElement>(null);
  // Following keeps the newest line in view only while the reader is at the bottom.
  const stick = useRef(true);

  const queryKey = ["manager", "logs", cluster, namespace, pod, container, tail, previous];
  const keyText = JSON.stringify(queryKey);
  // Read once; the lines after that arrive through the refresh below and are appended to this.
  const canAnalyze = useAccess().can("investigate", cluster, namespace);
  const logs = useQuery({
    queryKey,
    queryFn: () => api.logs(cluster, namespace, pod, { container, tail, previous }),
    staleTime: Infinity,
    gcTime: 0,
    refetchOnWindowFocus: false,
    refetchOnReconnect: false,
    placeholderData: keepPreviousData,
  });

  const coverage = useQuery({ queryKey: ["logs", "coverage", cluster], queryFn: () => logSources.coverage(cluster), staleTime: 60_000 });
  const stored = useQuery({
    queryKey: ["logs", "history", cluster, namespace, pod, logs.data?.container, range],
    queryFn: () => logSources.history(cluster, namespace, pod, { container: logs.data?.container, last: range || "1h", limit: STEP }),
    enabled: range !== "" && !logs.isPending,
    staleTime: Infinity,
    gcTime: 0,
    refetchOnWindowFocus: false,
    retry: false,
  });

  useEffect(() => {
    if (previous || range) return;
    const key = JSON.parse(keyText) as QueryKey;
    let busy = false;
    let stopped = false;
    const timer = setInterval(async () => {
      const current = queryClient.getQueryData<PodLogs>(key);
      if (busy || document.hidden || !current) return;
      busy = true;
      try {
        const since = stampOf(current.lines[current.lines.length - 1]);
        const opts = { container: current.container || undefined };
        const next = since
          ? await api.logsSince(cluster, namespace, pod, { ...opts, tail: STEP, since })
          : await api.logs(cluster, namespace, pod, { ...opts, tail, previous: false });
        if (stopped) return;
        queryClient.setQueryData<PodLogs>(key, (old) => {
          if (!old || !since) return next;
          if (next.lines.length === 0) return old;
          const lines = [...old.lines, ...next.lines];
          return { ...old, containers: next.containers, lines: lines.length > KEEP ? lines.slice(-TRIM_TO) : lines };
        });
        setStalled(false);
      } catch {
        if (!stopped) setStalled(true);
      } finally {
        busy = false;
      }
    }, POLL_MS);
    return () => {
      stopped = true;
      clearInterval(timer);
    };
  }, [keyText, previous, range, cluster, namespace, pod, tail, queryClient]);

  const live = range === "";
  const latest = (live ? logs.data?.lines : stored.data?.lines) ?? EMPTY;
  const shown = (live ? paused : null) ?? latest;
  const fresh = paused ? Math.max(0, latest.length - latest.lastIndexOf(paused[paused.length - 1]) - 1) : 0;
  const q = search.trim().toLowerCase();
  const matches = useMemo(() => (q ? shown.flatMap((line, i) => (line.toLowerCase().includes(q) ? [i] : [])) : []), [shown, q]);
  const matchSet = useMemo(() => new Set(matches), [matches]);
  const current = focus >= 0 ? focus : matches.length ? matches[((hit % matches.length) + matches.length) % matches.length] : -1;
  const jump = (line: string) => {
    const needle = line.slice(0, 80);
    const at = shown.findIndex((l) => splitStamp(l)[1].includes(needle));
    if (at >= 0) {
      setPaused(paused ?? latest);
      setFocus(at);
    }
  };

  // Which lines are drawn. One row high: the ones in view, by position. Wrapped: the newest
  // `limit`, stretched back to the line being looked at.
  const virtual = !wrap;
  const reach = current >= 0 ? Math.max(limit, shown.length - current + 20) : limit;
  const first = virtual ? Math.max(0, Math.floor(view.top / ROW) - OVERSCAN) : Math.max(0, shown.length - reach);
  const last = virtual ? Math.min(shown.length, Math.ceil((view.top + view.height) / ROW) + OVERSCAN) : shown.length;

  useEffect(() => {
    const el = box.current;
    if (current < 0 || !el) return;
    if (virtual) el.scrollTop = Math.max(0, current * ROW - el.clientHeight / 2);
    else el.querySelector(`[data-line="${current}"]`)?.scrollIntoView({ block: "center" });
  }, [current, virtual]);
  useEffect(() => {
    // Following: stay at the newest line unless the user is searching or has scrolled up to read.
    const el = box.current;
    if (el && !paused && !q && stick.current) el.scrollTop = el.scrollHeight;
  }, [latest.length, paused, q, wrap]);

  const text = (lines: string[]) =>
    lines
      .map((line) => {
        const [stamp, rest] = splitStamp(line);
        return stamps && stamp ? `${stamp.toISOString()} ${rest}` : rest;
      })
      .join("\n");
  const copy = async () => {
    try {
      await navigator.clipboard.writeText(text(shown));
      toast(`Copied ${shown.length} ${shown.length === 1 ? "line" : "lines"}`);
    } catch {
      toast.error("Copying needs HTTPS or localhost. Download the logs instead");
    }
  };
  const download = () => {
    const url = URL.createObjectURL(new Blob([text(shown)], { type: "text/plain" }));
    const a = document.createElement("a");
    a.href = url;
    a.download = `${pod}${logs.data?.container ? `-${logs.data.container}` : ""}.log`;
    a.click();
    URL.revokeObjectURL(url);
  };

  return (
    <div className="flex min-h-0 flex-col gap-3 p-6">
      <div className="flex flex-wrap items-center gap-2">
        {picker}
        {logs.data && logs.data.containers.length > 1 && (
          <select aria-label="Container" value={logs.data.container} onChange={(e) => setContainer(e.target.value)} className={control}>
            {logs.data.containers.map((c) => (
              <option key={c}>{c}</option>
            ))}
          </select>
        )}
        {coverage.data?.covered && (
          <select
            aria-label="Live logs or a time range"
            value={range}
            onChange={(e) => {
              setRange(e.target.value as HistoryRange | "");
              setPaused(null);
              setFocus(-1);
              setHit(0);
            }}
            className={control}
          >
            <option value="">Live</option>
            <optgroup label={`From ${coverage.data.name}`}>
              {HISTORY_RANGES.map(([id, label]) => (
                <option key={id} value={id}>
                  {label}
                </option>
              ))}
            </optgroup>
          </select>
        )}
        {live && (
          <select aria-label="Lines to start from" value={tail} onChange={(e) => setTail(Number(e.target.value))} className={control}>
            {[100, 500, 1000, 2000].map((n) => (
              <option key={n} value={n}>
                Last {n} lines
              </option>
            ))}
          </select>
        )}
        {live && <Switch checked={previous} onChange={setPrevious} label="Before last restart" />}
        {live && !previous && (
          <button type="button" className={toolButton(!paused)} aria-pressed={!paused} onClick={() => setPaused(paused ? null : latest)}>
            {paused ? (fresh ? `Resume · ${fresh} new` : "Resume") : "Following"}
          </button>
        )}
        {(live ? logs.isFetching : stored.isFetching) && <Spinner />}
        {!live && stored.data && (
          <span className="text-sm text-muted">
            {stored.data.truncated ? `The newest ${stored.data.lines.length} lines` : `${stored.data.lines.length} ${stored.data.lines.length === 1 ? "line" : "lines"}`} from{" "}
            {KIND_NAMES[stored.data.kind]}
          </span>
        )}
        {live && stalled && !previous && <span className="text-sm text-warning">Not updating. Trying again</span>}
        {live && canAnalyze && (
          <button
            type="button"
            onClick={() => setAnalyzing(true)}
            className="ml-auto flex h-8 items-center gap-1.5 rounded-lg border border-control px-2.5 text-sm font-medium text-fg transition-colors hover:border-subtle"
          >
            <SparkleIcon width={14} height={14} className="text-accent" />
            Analyze
          </button>
        )}
      </div>
      {live && analyzing && canAnalyze && (
        <LogAnalysisPanel
          cluster={cluster}
          namespace={namespace}
          pod={pod}
          container={logs.data?.container}
          previous={previous}
          onJump={jump}
          onClose={() => setAnalyzing(false)}
        />
      )}
      <div className="flex flex-wrap items-center gap-2">
        <div className="flex h-8 min-w-0 flex-1 items-center rounded-lg border border-control bg-bg focus-within:border-accent sm:max-w-80">
          <input
            type="search"
            value={search}
            onChange={(e) => {
              setSearch(e.target.value);
              setHit(0);
              setFocus(-1);
            }}
            onKeyDown={(e) => e.key === "Enter" && setHit((h) => h + (e.shiftKey ? -1 : 1))}
            placeholder="Search logs"
            aria-label="Search logs"
            className="h-full min-w-0 flex-1 rounded-lg bg-transparent px-2.5 text-sm"
          />
          {q && (
            <span className="shrink-0 px-2 text-xs tabular-nums text-subtle">
              {matches.length ? `${matches.indexOf(current) + 1} of ${matches.length}` : "0"}
            </span>
          )}
          <button type="button" aria-label="Previous match" disabled={!matches.length} onClick={() => setHit((h) => h - 1)} className="px-1.5 text-subtle hover:text-fg disabled:opacity-30">
            ↑
          </button>
          <button type="button" aria-label="Next match" disabled={!matches.length} onClick={() => setHit((h) => h + 1)} className="px-1.5 pr-2 text-subtle hover:text-fg disabled:opacity-30">
            ↓
          </button>
        </div>
        <button type="button" className={toolButton(wrap)} onClick={() => setWrap(!wrap)} aria-pressed={wrap}>
          Wrap
        </button>
        <button type="button" className={toolButton(stamps)} onClick={() => setStamps(!stamps)} aria-pressed={stamps}>
          Timestamps
        </button>
        <button type="button" className={toolButton(false)} onClick={copy} disabled={shown.length === 0}>
          Copy
        </button>
        <button type="button" className={toolButton(false)} onClick={download} disabled={shown.length === 0}>
          Download
        </button>
      </div>
      {(live ? logs.isPending : stored.isPending) && <SkeletonRows rows={8} />}
      {live && logs.error && !logs.data && <ErrorState title="The logs did not load" error={logs.error} onRetry={() => logs.refetch()} />}
      {!live && stored.error && <ErrorState title="The earlier logs did not load" error={stored.error} onRetry={() => stored.refetch()} />}
      {!live && stored.data && shown.length === 0 && (
        <EmptyState
          title="Nothing in This Range"
          text={`${coverage.data?.name ?? "The log source"} has no lines of this container from ${HISTORY_RANGES.find(([id]) => id === range)?.[1].toLowerCase()}`}
          action={
            <button type="button" className={toolButton(false)} onClick={() => setRange("")}>
              Show Live Logs
            </button>
          }
        />
      )}
      {live && logs.data && shown.length === 0 && (
        <EmptyState
          title={previous ? "Nothing From Before the Last Restart" : "No Logs Yet"}
          text={previous ? "This container has not restarted, or the earlier logs are gone" : "This container has not written anything. New lines show up here as they are written"}
          action={
            previous ? (
              <button type="button" className={toolButton(false)} onClick={() => setPrevious(false)}>
                Show Current Logs
              </button>
            ) : undefined
          }
        />
      )}
      {shown.length > 0 && (
        <div
          ref={box}
          tabIndex={0}
          role="log"
          aria-label={`Logs of ${pod}`}
          onScroll={(e) => {
            const el = e.currentTarget;
            stick.current = el.scrollHeight - el.scrollTop - el.clientHeight < 2 * ROW;
            if (virtual) setView({ top: el.scrollTop, height: el.clientHeight });
          }}
          className="max-h-[70vh] min-h-48 overflow-auto rounded-lg bg-terminal py-3 font-mono text-xs leading-5 text-terminal-fg"
        >
          {!virtual && first > 0 && (
            <button type="button" onClick={() => setLimit(reach + WINDOW)} className="mx-4 mb-2 rounded border border-terminal-fg/20 px-2 py-0.5 text-terminal-fg/70 hover:text-terminal-fg">
              Show {Math.min(WINDOW, first)} Earlier Lines ({first} more)
            </button>
          )}
          <div className={virtual ? "w-max min-w-full" : ""}>
            {virtual && first > 0 && <div style={{ height: first * ROW }} aria-hidden="true" />}
            {shown.slice(first, last).map((line, i) => {
              const index = first + i;
              return <LogRow key={index} line={line} index={index} wrap={wrap} stamps={stamps} mark={index === current ? "current" : matchSet.has(index) ? "match" : ""} />;
            })}
            {virtual && last < shown.length && <div style={{ height: (shown.length - last) * ROW }} aria-hidden="true" />}
          </div>
        </div>
      )}
    </div>
  );
}

const EMPTY: string[] = [];

/** Logs of a workload or Service: all of its pods as one stream, or one pod (the ones with problems first). */
export function WorkloadLogs({
  cluster,
  kind,
  namespace,
  name,
}: {
  cluster: string;
  kind: KindInfo;
  namespace: string;
  name: string;
}) {
  const ref = { group: kind.group, version: kind.version, resource: kind.resource, namespace, name };
  const pods = useQuery({
    queryKey: ["manager", "workload-pods", cluster, ref],
    queryFn: () => api.workloadPods(cluster, ref),
    refetchInterval: 15_000,
  });
  // "" is every pod as one stream; a workload with a single pod opens on that pod.
  const [chosen, setChosen] = useState<string | undefined>();
  const list = pods.data ?? [];
  const all = chosen === ALL_PODS || (chosen === undefined && list.length > 1);
  const pod = list.find((p) => p.name === chosen)?.name ?? list[0]?.name;

  if (pods.error && !pods.data) return <ErrorState title="The pods did not load" error={pods.error} onRetry={() => pods.refetch()} />;
  if (pods.isPending) return <SkeletonRows rows={6} className="p-6" />;
  const picker = (
    <select aria-label="Pod" value={all ? ALL_PODS : (pod ?? ALL_PODS)} onChange={(e) => setChosen(e.target.value)} className={`${control} max-w-full`}>
      <option value={ALL_PODS}>All pods</option>
      {list.map((p) => (
        <option key={p.name} value={p.name}>
          {p.name} · {p.status}
          {p.restarts ? `, ${p.restarts} restarts` : ""}
        </option>
      ))}
    </select>
  );
  if (all) return <TailLogs cluster={cluster} namespace={namespace} source={ref} workload={name} picker={picker} />;
  if (!pod)
    return (
      <EmptyState
        title="No Pods to Read Logs From"
        text={kind.kind === "Service" ? "No pods match this Service's selector. Check its selector on the YAML tab" : `This ${kind.kind} has no pods right now. The Events tab says why`}
      />
    );
  return <PodLogsView key={pod} cluster={cluster} namespace={namespace} pod={pod} picker={picker} />;
}

const ALL_PODS = "";
