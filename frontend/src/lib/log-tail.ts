import { API_BASE_URL } from "@/lib/api";

/** Logs of several pods as one stream (the server follows them and sends lines in time order). */

export type TailPod = { name: string; status: string; containers: string[]; following: boolean; waiting: boolean };
export type TailPods = {
  pods: TailPod[];
  /** Pods the selector matches (at most what the server lists; `more` says there are others). */
  total: number;
  more?: boolean;
  followed: number;
  limit?: number;
  selector?: string;
  error: string;
};
/** One line as the server sends it: pod, container, timestamp as Kubernetes wrote it, text. */
export type TailWire = { p: string; c: string; t: string; m: string };
export type TailBatch = { lines: TailWire[]; skipped: { pod: string; container: string; lines: number }[] };

export type TailSource =
  | { group: string; version: string; resource: string; name: string }
  | { selector: string };

/** What a label selector may hold; the cluster checks the grammar itself. */
export const SELECTOR = /^[A-Za-z0-9._/=!,() -]{1,500}$/;
export const TAIL_CHOICES = [10, 50, 100, 500];

export function tailUrl(clusterId: string, namespace: string, source: TailSource, opts: { lines: number; container?: string }): string {
  const params = new URLSearchParams({ cluster_id: clusterId, namespace, lines: String(opts.lines) });
  for (const [key, value] of Object.entries(source)) if (value) params.set(key, value);
  if (opts.container) params.set("container", opts.container);
  return `${API_BASE_URL}/api/v1/manager/logs/follow?${params}`;
}

/** A timestamp as two numbers that sort: milliseconds, and the nanoseconds inside that millisecond. */
export function stampParts(stamp: string): [number, number] {
  const at = Date.parse(stamp);
  if (Number.isNaN(at)) return [0, 0];
  const fraction = /\.(\d+)/.exec(stamp)?.[1] ?? "";
  return [at, Number(fraction.padEnd(9, "0").slice(3, 9))];
}
