"use client";

import { memo, useEffect, useMemo, useRef, useState, type ReactNode } from "react";

import { levelClass, toolButton } from "@/components/manager/log-lines";
import { control } from "@/components/settings/fields";
import { EmptyState, ErrorState, SkeletonRows } from "@/components/states";
import { useToast } from "@/components/toast";
import { SELECTOR, stampParts, TAIL_CHOICES, tailUrl, type TailBatch, type TailPods, type TailSource } from "@/lib/log-tail";

/** Lines kept in the page; the oldest go first. */
const KEEP = 5_000;
const TRIM_TO = 4_000;
/** Lines drawn at first, the newest ones; more on request. */
const WINDOW = 500;
const ROW = 20;

/** One colour per pod, from the terminal tokens. Past eight pods they repeat; the name is always there. */
const POD_TEXT = [
  "text-terminal-pod-1",
  "text-terminal-pod-2",
  "text-terminal-pod-3",
  "text-terminal-pod-4",
  "text-terminal-pod-5",
  "text-terminal-pod-6",
  "text-terminal-pod-7",
  "text-terminal-pod-8",
];
const POD_DOT = [
  "bg-terminal-pod-1",
  "bg-terminal-pod-2",
  "bg-terminal-pod-3",
  "bg-terminal-pod-4",
  "bg-terminal-pod-5",
  "bg-terminal-pod-6",
  "bg-terminal-pod-7",
  "bg-terminal-pod-8",
];

type Row = {
  id: number;
  pod: string;
  container: string;
  stamp: string;
  /** Milliseconds, and the nanoseconds inside that millisecond: together they sort by time. */
  at: number;
  sub: number;
  text: string;
  /** A note from KubeiQ (lines that were skipped), not a line a pod wrote. */
  note?: boolean;
};

const before = (a: Row, b: Row) => a.at - b.at || a.sub - b.sub || a.id - b.id;

function Marked({ text, q }: { text: string; q: string }) {
  if (!q) return text;
  const parts: ReactNode[] = [];
  const lower = text.toLowerCase();
  let from = 0;
  for (let at = lower.indexOf(q); at >= 0 && parts.length < 40; at = lower.indexOf(q, from)) {
    parts.push(text.slice(from, at));
    parts.push(
      <mark key={at} className="rounded-sm bg-terminal-warn/30 text-inherit">
        {text.slice(at, at + q.length)}
      </mark>,
    );
    from = at + q.length;
  }
  parts.push(text.slice(from));
  return parts;
}

const TailRow = memo(function TailRow({ row, label, colour, wrap, stamps, q }: { row: Row; label: string; colour: string; wrap: boolean; stamps: boolean; q: string }) {
  if (row.note)
    return (
      <div className="px-4 italic text-terminal-fg/50">
        <span className={`mr-3 not-italic ${colour}`}>{label}</span>
        {row.text}
      </div>
    );
  return (
    <div className={`px-4 ${wrap ? "whitespace-pre-wrap break-words [contain-intrinsic-size:auto_1.25rem] [content-visibility:auto]" : "h-5 whitespace-pre"} ${levelClass(row.text)}`}>
      {stamps && row.at > 0 && <span className="mr-3 select-none text-terminal-fg/40">{new Date(row.at).toLocaleTimeString()}</span>}
      <span title={`${row.pod} / ${row.container}`} className={`mr-3 ${colour}`}>
        {label}
      </span>
      <Marked text={row.text} q={q} />
    </div>
  );
});

type Options = { lines: number; container: string; wrap: boolean; stamps: boolean; filter: string };

/**
 * The logs of every pod of a workload, or of a label selector, as one stream in time order.
 * Each line names its pod in that pod's colour. Following keeps up with a rollout: new pods
 * join, the ones that are gone leave (their lines stay). Filter, hide pods, pause, copy, download.
 */
export function TailLogs({
  cluster,
  namespace,
  source,
  workload,
  picker,
}: {
  cluster: string;
  namespace: string;
  source: TailSource;
  /** The workload's name: its pods are labelled without it. */
  workload?: string;
  /** Shown first in the controls row, e.g. the pod picker of a workload. */
  picker?: ReactNode;
}) {
  const [options, setOptions] = useState<Options>({ lines: 50, container: "", wrap: true, stamps: true, filter: "" });
  // A selector typed here replaces the workload's own, within the same namespace.
  const [selector, setSelector] = useState("");
  const [attempt, setAttempt] = useState(0);
  const active: TailSource = selector ? { selector } : source;
  const url = tailUrl(cluster, namespace, active, { lines: options.lines, container: options.container || undefined });
  return (
    <TailView
      key={`${url} ${attempt}`}
      url={url}
      name={"selector" in active ? "logs" : active.name}
      prefix={selector ? "" : workload ? `${workload}-` : ""}
      options={options}
      onOptions={(next) => setOptions({ ...options, ...next })}
      selector={selector}
      onSelector={setSelector}
      canReset={!("selector" in source)}
      onRetry={() => setAttempt(attempt + 1)}
      picker={picker}
    />
  );
}

function TailView({
  url,
  name,
  prefix,
  options,
  onOptions,
  selector,
  onSelector,
  canReset,
  onRetry,
  picker,
}: {
  url: string;
  name: string;
  prefix: string;
  options: Options;
  onOptions: (next: Partial<Options>) => void;
  selector: string;
  onSelector: (selector: string) => void;
  canReset: boolean;
  onRetry: () => void;
  picker?: ReactNode;
}) {
  const toast = useToast();
  const { wrap, stamps, filter } = options;
  const [rows, setRows] = useState<Row[]>([]);
  const [pods, setPods] = useState<TailPods | null>(null);
  const [state, setState] = useState<"open" | "stalled" | "failed" | "busy" | "denied">("open");
  // How many views one person may have open, when that is the limit that was reached.
  const [most, setMost] = useState<number | null>(null);
  const [paused, setPaused] = useState<Row[] | null>(null);
  const [hidden, setHidden] = useState<Set<string>>(new Set());
  const [limit, setLimit] = useState(WINDOW);
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState(selector);
  const [colours, setColours] = useState<Map<string, number>>(new Map());
  const box = useRef<HTMLDivElement>(null);
  const stick = useRef(true);

  useEffect(() => {
    const source = new EventSource(url, { withCredentials: true });
    let next = 1;
    // The newest line taken per container: after a reconnect the server sends its tail again.
    const last = new Map<string, Row>();
    const seen = new Map<string, number>();
    const colour = (pod: string) => {
      if (!seen.has(pod)) {
        seen.set(pod, seen.size % POD_TEXT.length);
        setColours(new Map(seen));
      }
    };
    source.addEventListener("pods", (event) => {
      const data = JSON.parse((event as MessageEvent).data) as TailPods;
      for (const pod of data.pods) colour(pod.name);
      setPods(data);
      setState("open");
    });
    source.addEventListener("busy", (event) => {
      const data = JSON.parse((event as MessageEvent).data || "{}") as { limit?: string; most?: number };
      setMost(data.limit === "yours" && data.most ? data.most : null);
      setState("busy");
      source.close();
    });
    // The server asks again while the view is open: access to these logs ended.
    source.addEventListener("denied", () => {
      setState("denied");
      source.close();
    });
    source.addEventListener("lines", (event) => {
      const batch = JSON.parse((event as MessageEvent).data) as TailBatch;
      const fresh: Row[] = [];
      for (const line of batch.lines) {
        const [at, sub] = stampParts(line.t);
        const row: Row = { id: next++, pod: line.p, container: line.c, stamp: line.t, at, sub, text: line.m };
        const key = `${line.p}/${line.c}`;
        const had = last.get(key);
        if (had && at > 0 && (at < had.at || (at === had.at && (sub < had.sub || (sub === had.sub && row.text === had.text))))) continue;
        last.set(key, row);
        colour(line.p);
        fresh.push(row);
      }
      for (const lost of batch.skipped) {
        const had = last.get(`${lost.pod}/${lost.container}`);
        fresh.push({
          id: next++,
          pod: lost.pod,
          container: lost.container,
          stamp: "",
          at: had?.at ?? 0,
          sub: had?.sub ?? 0,
          text: `${lost.lines} earlier ${lost.lines === 1 ? "line was" : "lines were"} left out: this pod writes faster than a page can show`,
          note: true,
        });
      }
      if (fresh.length === 0) return;
      setRows((old) => {
        const all = [...old, ...fresh];
        // Batches come in order; a pod that was slow to answer can still bring older lines.
        if (old.length && before(fresh[0], old[old.length - 1]) < 0) all.sort(before);
        return all.length > KEEP ? all.slice(-TRIM_TO) : all;
      });
      setState("open");
    });
    source.onerror = () => setState(source.readyState === EventSource.CLOSED ? "failed" : "stalled");
    return () => source.close();
  }, [url]);

  const shown = paused ?? rows;
  const fresh = paused ? Math.max(0, rows.length - rows.findLastIndex((r) => r.id === paused[paused.length - 1]?.id) - 1) : 0;
  const q = filter.trim().toLowerCase();
  const visible = useMemo(
    () => shown.filter((r) => !hidden.has(r.pod) && (!q || r.text.toLowerCase().includes(q) || r.pod.toLowerCase().includes(q))),
    [shown, hidden, q],
  );
  const first = Math.max(0, visible.length - limit);
  const containers = useMemo(() => [...new Set((pods?.pods ?? []).flatMap((p) => p.containers))].sort(), [pods]);
  const manyContainers = containers.length > 1 && !options.container;
  const label = (row: { pod: string; container: string }) => {
    const pod = prefix && row.pod.startsWith(prefix) ? row.pod.slice(prefix.length) : row.pod;
    return manyContainers ? `${pod}/${row.container}` : pod;
  };

  useEffect(() => {
    // Following: stay at the newest line unless the reader has scrolled up.
    const el = box.current;
    if (el && !paused && stick.current) el.scrollTop = el.scrollHeight;
  }, [visible.length, paused, wrap]);

  const text = () =>
    visible
      .filter((r) => !r.note)
      .map((r) => `${stamps && r.stamp ? `${r.stamp} ` : ""}${r.pod}${manyContainers ? `/${r.container}` : ""} ${r.text}`)
      .join("\n");
  const copy = async () => {
    try {
      await navigator.clipboard.writeText(text());
      toast(`Copied ${visible.length} ${visible.length === 1 ? "line" : "lines"}`);
    } catch {
      toast.error("Copying needs HTTPS or localhost. Download the logs instead");
    }
  };
  const download = () => {
    const link = URL.createObjectURL(new Blob([text()], { type: "text/plain" }));
    const a = document.createElement("a");
    a.href = link;
    a.download = `${name}.log`;
    a.click();
    URL.revokeObjectURL(link);
  };
  const applySelector = () => {
    const value = draft.trim();
    if (value && !SELECTOR.test(value)) return;
    setEditing(false);
    onSelector(value);
  };

  const followed = pods?.pods.filter((p) => p.following) ?? [];
  const waiting = pods?.pods.filter((p) => p.waiting).length ?? 0;
  const over = pods ? pods.total - followed.length - waiting : 0;
  const total = pods ? `${pods.total}${pods.more ? "+" : ""}` : "";
  const draftBad = Boolean(draft.trim()) && !SELECTOR.test(draft.trim());

  return (
    <div className="flex min-h-0 flex-col gap-3 p-6">
      <div className="flex flex-wrap items-center gap-2">
        {picker}
        {(containers.length > 1 || options.container) && (
          <select aria-label="Container" value={options.container} onChange={(e) => onOptions({ container: e.target.value })} className={control}>
            <option value="">All containers</option>
            {[...new Set([...containers, options.container].filter(Boolean))].map((c) => (
              <option key={c}>{c}</option>
            ))}
          </select>
        )}
        <select aria-label="Earlier lines per pod" value={options.lines} onChange={(e) => onOptions({ lines: Number(e.target.value) })} className={control}>
          {TAIL_CHOICES.map((n) => (
            <option key={n} value={n}>
              Last {n} lines per pod
            </option>
          ))}
        </select>
        <button type="button" className={toolButton(!paused)} aria-pressed={!paused} onClick={() => setPaused(paused ? null : rows)}>
          {paused ? (fresh ? `Resume · ${fresh} new` : "Resume") : "Following"}
        </button>
        {state === "stalled" && <span className="text-sm text-warning">Not updating. Trying again</span>}
      </div>

      <div className="flex flex-wrap items-center gap-2">
        <input
          type="search"
          value={filter}
          onChange={(e) => onOptions({ filter: e.target.value })}
          placeholder="Filter lines"
          aria-label="Filter lines"
          className={`${control} min-w-0 flex-1 sm:max-w-80`}
        />
        {q && (
          <span className="text-xs tabular-nums text-subtle">
            {visible.length} of {shown.length}
          </span>
        )}
        <button type="button" className={toolButton(wrap)} onClick={() => onOptions({ wrap: !wrap })} aria-pressed={wrap}>
          Wrap
        </button>
        <button type="button" className={toolButton(stamps)} onClick={() => onOptions({ stamps: !stamps })} aria-pressed={stamps}>
          Timestamps
        </button>
        <button type="button" className={toolButton(false)} onClick={copy} disabled={visible.length === 0}>
          Copy
        </button>
        <button type="button" className={toolButton(false)} onClick={download} disabled={visible.length === 0}>
          Download
        </button>
      </div>

      {pods && !pods.error && (
        <div className="flex flex-col gap-2">
          <div className="flex flex-wrap items-center gap-x-2 gap-y-1 text-sm text-muted">
            {editing ? (
              <form
                className="flex min-w-0 flex-1 flex-wrap items-center gap-2"
                onSubmit={(e) => {
                  e.preventDefault();
                  applySelector();
                }}
              >
                <input
                  autoFocus
                  value={draft}
                  onChange={(e) => setDraft(e.target.value)}
                  placeholder="app=web,tier!=cache"
                  aria-label="Label selector"
                  aria-invalid={draftBad}
                  className={`${control} min-w-0 flex-1 font-mono sm:max-w-96`}
                />
                <button type="submit" disabled={draftBad} className={toolButton(false)}>
                  Follow
                </button>
                <button type="button" className={toolButton(false)} onClick={() => setEditing(false)}>
                  Cancel
                </button>
                {draftBad && <span className="text-danger">Use labels such as app=web, separated by commas</span>}
                {!draftBad && canReset && <span className="text-subtle">Leave it empty to follow this workload again</span>}
              </form>
            ) : (
              <>
                <span>
                  Following {followed.length} of {total} {pods.total === 1 ? "pod" : "pods"}
                  {pods.selector ? " with" : ""}
                </span>
                {pods.selector && <code className="break-all font-mono text-xs text-fg">{pods.selector}</code>}
                <button
                  type="button"
                  className="text-accent hover:underline"
                  onClick={() => {
                    setDraft(selector || pods.selector || "");
                    setEditing(true);
                  }}
                >
                  Change
                </button>
              </>
            )}
          </div>
          {(over > 0 || waiting > 0) && (
            <p className="text-sm text-muted">
              {over > 0 && `${pods.limit ?? followed.length} pods are followed at once, so ${over} ${over === 1 ? "is" : "are"} left out. A narrower selector chooses which. `}
              {waiting > 0 && `${waiting} ${waiting === 1 ? "has" : "have"} not started and ${waiting === 1 ? "joins" : "join"} when ${waiting === 1 ? "it does" : "they do"}.`}
            </p>
          )}
          {followed.length > 0 && (
            <div className="flex flex-wrap gap-1.5">
              {followed.map((pod) => {
                const off = hidden.has(pod.name);
                return (
                  <button
                    key={pod.name}
                    type="button"
                    aria-pressed={!off}
                    title={off ? `Show ${pod.name}` : `Hide ${pod.name}`}
                    onClick={() => {
                      const next = new Set(hidden);
                      if (off) next.delete(pod.name);
                      else next.add(pod.name);
                      setHidden(next);
                    }}
                    className={`flex h-7 items-center gap-1.5 rounded-md border px-2 font-mono text-xs transition-colors ${off ? "border-border text-subtle line-through" : "border-control text-fg hover:border-subtle"}`}
                  >
                    <span aria-hidden="true" className={`size-2 rounded-full ${off ? "bg-control" : POD_DOT[colours.get(pod.name) ?? 0]}`} />
                    {label({ pod: pod.name, container: "" }).replace(/\/$/, "")}
                    {pod.status !== "Running" && <span className="font-sans text-warning">{pod.status}</span>}
                  </button>
                );
              })}
            </div>
          )}
        </div>
      )}

      {state === "busy" && (
        <ErrorState
          title="Too Many Log Views Are Open"
          error={most ? `You can have ${most} open at once. Close one in another tab, then try again` : "Too many people are following logs right now. Try again in a moment"}
          onRetry={onRetry}
        />
      )}
      {state === "denied" && <ErrorState title="The Logs Stopped" error="You can no longer read logs in this namespace. Ask an admin if that is unexpected" onRetry={onRetry} />}
      {state === "failed" && rows.length === 0 && <ErrorState title="The logs did not load" error="KubeiQ could not open the stream" onRetry={onRetry} />}
      {state !== "busy" && state !== "failed" && !pods && <SkeletonRows rows={8} />}
      {pods?.error && rows.length === 0 && <ErrorState title="The logs did not load" error={pods.error} onRetry={onRetry} />}
      {pods && !pods.error && pods.total === 0 && rows.length === 0 && (
        <EmptyState title="No Pods to Read Logs From" text={pods.selector ? "No pod in this namespace has these labels right now. They join here when they start" : "This workload has no pods right now. The Events tab says why"} />
      )}
      {pods && !pods.error && pods.total > 0 && shown.length === 0 && state !== "busy" && state !== "denied" && (
        <EmptyState title="No Logs Yet" text="These pods have not written anything. New lines show up here as they are written" />
      )}
      {shown.length > 0 && visible.length === 0 && <EmptyState title="No Lines Match" text="Change the filter, or show the pods you have hidden" />}
      {visible.length > 0 && state !== "denied" && (
        <div
          ref={box}
          tabIndex={0}
          role="log"
          aria-label={`Logs of ${name}`}
          onScroll={(e) => {
            const el = e.currentTarget;
            stick.current = el.scrollHeight - el.scrollTop - el.clientHeight < 2 * ROW;
          }}
          className="max-h-[70vh] min-h-48 overflow-auto rounded-lg bg-terminal py-3 font-mono text-xs leading-5 text-terminal-fg"
        >
          {first > 0 && (
            <button type="button" onClick={() => setLimit(limit + WINDOW)} className="mx-4 mb-2 rounded border border-terminal-fg/20 px-2 py-0.5 text-terminal-fg/70 hover:text-terminal-fg">
              Show {Math.min(WINDOW, first)} Earlier Lines ({first} more)
            </button>
          )}
          <div className={wrap ? "" : "w-max min-w-full"}>
            {visible.slice(first).map((row) => (
              <TailRow key={row.id} row={row} label={label(row)} colour={POD_TEXT[colours.get(row.pod) ?? 0]} wrap={wrap} stamps={stamps} q={q} />
            ))}
          </div>
        </div>
      )}
    </div>
  );
}
