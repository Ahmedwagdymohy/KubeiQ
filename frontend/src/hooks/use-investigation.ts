"use client";

import { useQueryClient } from "@tanstack/react-query";
import { useCallback, useEffect, useRef, useState } from "react";

import {
  api,
  ApiError,
  streamInvestigation,
  type Investigation,
  type InvestigationStatus,
  type ProgressEvent,
} from "@/lib/api";

/** What a scan covers: one cluster, and one namespace or all of them (null). */
export type ScanScope = { clusterId: string; namespace: string | null };

type State = {
  id: string | null;
  status: InvestigationStatus | null;
  events: ProgressEvent[];
  investigation: Investigation | null;
  /** The scan on screen, known from the moment it starts (before the first result). */
  scope: ScanScope | null;
  error: string | null;
  /** True when the investigation asked for does not exist (or is not visible to this user). */
  notFound: boolean;
};

/** The last thing asked for, so a failure can be tried again. */
type Request = { kind: "start"; scope: ScanScope } | { kind: "open"; id: string };

const EMPTY: State = {
  id: null,
  status: null,
  events: [],
  investigation: null,
  scope: null,
  error: null,
  notFound: false,
};

/** Live progress is shown one step at a time so fast scans are still readable. */
const STEP_MS = 180;

const prefersReducedMotion = () =>
  typeof window !== "undefined" && window.matchMedia("(prefers-reduced-motion: reduce)").matches;

const finished = (status: InvestigationStatus | null) =>
  status === "completed" || status === "failed";

function mergeEvents(current: ProgressEvent[], incoming: ProgressEvent): ProgressEvent[] {
  if (current.some((e) => e.seq === incoming.seq)) return current;
  return [...current, incoming].sort((a, b) => a.seq - b.seq);
}

function fromInvestigation(investigation: Investigation): State {
  return {
    id: investigation.id,
    status: investigation.status,
    events: investigation.events,
    investigation,
    scope: { clusterId: investigation.cluster_id, namespace: investigation.namespace },
    error: null,
    notFound: false,
  };
}

/** Start an investigation or open a past one, and follow its live progress. */
export function useInvestigation() {
  const queryClient = useQueryClient();
  const [state, setState] = useState<State>(EMPTY);
  const [loadingId, setLoadingId] = useState<string | null>(null);
  const closeStream = useRef<(() => void) | null>(null);
  const latestRequest = useRef<string | null>(null);
  const queue = useRef<ProgressEvent[]>([]);
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const onDrained = useRef<(() => void) | null>(null);
  const lastRequest = useRef<Request | null>(null);

  const resetPacer = useCallback(() => {
    if (timer.current) clearTimeout(timer.current);
    timer.current = null;
    queue.current = [];
    onDrained.current = null;
  }, []);

  // Finished investigations never change, so cache them forever: switching back is instant.
  const load = useCallback(
    (id: string) =>
      queryClient.fetchQuery({
        queryKey: ["investigation", id],
        queryFn: () => api.investigation(id),
        staleTime: (query) => (finished(query.state.data?.status ?? null) ? Infinity : 0),
      }),
    [queryClient],
  );

  const follow = useCallback(
    (id: string) => {
      closeStream.current?.();
      resetPacer();
      const paced = !prefersReducedMotion();

      const show = (event: ProgressEvent) =>
        setState((s) =>
          s.id === id ? { ...s, status: "running", events: mergeEvents(s.events, event) } : s,
        );

      // Real events, replayed at a readable pace; never slower than the backend itself.
      const pump = () => {
        const next = queue.current.shift();
        if (next) {
          show(next);
          timer.current = setTimeout(pump, STEP_MS);
          return;
        }
        timer.current = null;
        const done = onDrained.current;
        onDrained.current = null;
        done?.();
      };

      const finish = async () => {
        try {
          queryClient.removeQueries({ queryKey: ["investigation", id] });
          const investigation = await load(id);
          setState((s) => (s.id === id ? fromInvestigation(investigation) : s));
        } catch (err) {
          setState((s) => (s.id === id ? { ...s, error: (err as Error).message } : s));
        }
        queryClient.invalidateQueries({ queryKey: ["investigations"] });
      };

      closeStream.current = streamInvestigation(
        id,
        (event) => {
          if (!paced) return show(event);
          queue.current.push(event);
          if (!timer.current) pump();
        },
        () => {
          if (timer.current || queue.current.length) onDrained.current = finish;
          else void finish();
        },
      );
    },
    [load, queryClient, resetPacer],
  );

  const start = useCallback(
    async (clusterId: string, namespace: string | null) => {
      closeStream.current?.();
      resetPacer();
      latestRequest.current = null;
      const scope = { clusterId, namespace };
      lastRequest.current = { kind: "start", scope };
      setLoadingId(null);
      setState({ ...EMPTY, scope, status: "queued" });
      try {
        const created = await api.startInvestigation(clusterId, namespace);
        setState({ ...EMPTY, scope, id: created.id, status: created.status });
        queryClient.invalidateQueries({ queryKey: ["investigations"] });
        follow(created.id);
      } catch (err) {
        setState({ ...EMPTY, scope, error: err instanceof ApiError ? err.message : "The scan could not start" });
      }
    },
    [follow, queryClient, resetPacer],
  );

  // Keeps the current view on screen until the next investigation has loaded (no flicker).
  // Resolves with the investigation once it is on screen, or null if it failed or was replaced.
  const open = useCallback(
    async (id: string): Promise<Investigation | null> => {
      latestRequest.current = id;
      lastRequest.current = { kind: "open", id };
      setLoadingId(id);
      try {
        const investigation = await load(id);
        if (latestRequest.current !== id) return null; // a newer click won
        closeStream.current?.();
        resetPacer();
        setState(fromInvestigation(investigation));
        if (!finished(investigation.status)) follow(id);
        return investigation;
      } catch (err) {
        if (latestRequest.current === id) {
          closeStream.current?.();
          resetPacer();
          setState({
            ...EMPTY,
            error: (err as Error).message,
            notFound: err instanceof ApiError && (err.status === 404 || err.status === 403),
          });
        }
        return null;
      } finally {
        setLoadingId((current) => (current === id ? null : current));
      }
    },
    [follow, load, resetPacer],
  );

  useEffect(
    () => () => {
      closeStream.current?.();
      resetPacer();
    },
    [resetPacer],
  );

  /** Run the last request again after it failed. */
  const retry = useCallback((): Promise<Investigation | null> => {
    const last = lastRequest.current;
    if (last?.kind === "open") return open(last.id);
    if (last?.kind === "start") void start(last.scope.clusterId, last.scope.namespace);
    return Promise.resolve(null);
  }, [open, start]);

  const running = state.status === "queued" || state.status === "running";
  return { ...state, running, loading: loadingId !== null, loadingId, start, open, retry };
}
