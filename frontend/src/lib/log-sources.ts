import { apiRequest, jsonBody } from "@/lib/api";

/** Log sources (Settings › Log Sources): history from Loki, Elasticsearch or OpenSearch. */

export type LogSourceKind = "loki" | "elasticsearch" | "opensearch";
export type LogSourceAuth = "none" | "basic" | "bearer";
/** How the store names what KubeiQ filters on. Time and line are for documents only. */
export type LogSourceFields = { namespace: string; pod: string; container: string; timestamp: string; message: string };

export type LogSource = {
  id: string;
  name: string;
  kind: LogSourceKind;
  url: string;
  auth: LogSourceAuth;
  username: string | null;
  secret_set: boolean;
  tenant: string | null;
  index: string | null;
  /** Empty: every cluster. */
  clusters: string[];
  fields: LogSourceFields;
  /** The label that tells clusters apart in the store. Needed unless one cluster is named. */
  cluster_field: string | null;
  /** That label's value per cluster ID. */
  cluster_values: Record<string, string>;
  /** Set when the source is not used until it is edited, with what to fill in. */
  problem: string | null;
  ca_cert: string | null;
  created_by: string;
  updated_at: string;
};

export type LogSourceInput = {
  name: string;
  kind: LogSourceKind;
  url: string;
  auth: LogSourceAuth;
  username?: string;
  /** Left out: the saved one is kept. */
  secret?: string;
  tenant?: string;
  index?: string;
  clusters: string[];
  fields: LogSourceFields;
  cluster_field?: string;
  /** A cluster left out is asked for by its ID. */
  cluster_values?: Record<string, string>;
  ca_cert?: string;
};

/** `warning`: it answers, but reads could mix clusters or find nothing. */
export type LogSourceTest = { ok: boolean; message: string; detail: string | null; warning: string | null };
export type LogCoverage = { covered: boolean; name: string | null; kind: LogSourceKind | null };
export type StoredLogs = { source: string; kind: LogSourceKind; container: string | null; lines: string[]; truncated: boolean };
export type HistoryRange = "1h" | "6h" | "24h" | "7d";

export const KIND_NAMES: Record<LogSourceKind, string> = { loki: "Loki", elasticsearch: "Elasticsearch", opensearch: "OpenSearch" };
export const HISTORY_RANGES: [HistoryRange, string][] = [
  ["1h", "Last hour"],
  ["6h", "Last 6 hours"],
  ["24h", "Last 24 hours"],
  ["7d", "Last 7 days"],
];

const DOCUMENT_FIELDS: LogSourceFields = {
  namespace: "kubernetes.namespace_name",
  pod: "kubernetes.pod_name",
  container: "kubernetes.container_name",
  timestamp: "@timestamp",
  message: "message",
};
/** The names the usual shippers write (Promtail and Alloy; Fluent Bit and Fluentd). */
export const DEFAULT_FIELDS: Record<LogSourceKind, LogSourceFields> = {
  loki: { namespace: "namespace", pod: "pod", container: "container", timestamp: "@timestamp", message: "message" },
  elasticsearch: DOCUMENT_FIELDS,
  opensearch: DOCUMENT_FIELDS,
};
export const DEFAULT_INDEX = "logstash-*";

const BASE = "/api/v1/settings/log-sources";

export const logSources = {
  list: () => apiRequest<LogSource[]>(BASE),
  save: (body: LogSourceInput, id?: string) => apiRequest<LogSource>(id ? `${BASE}/${id}` : BASE, jsonBody(id ? "PUT" : "POST", body)),
  remove: (id: string) => apiRequest<void>(`${BASE}/${id}`, { method: "DELETE" }),
  /** Try what is in the form; nothing is saved. `id`: the source being edited, for its saved secret. */
  testForm: (source: LogSourceInput, id?: string) => apiRequest<LogSourceTest>(`${BASE}/test`, jsonBody("POST", { source, id })),
  test: (id: string) => apiRequest<LogSourceTest>(`${BASE}/${id}/test`, jsonBody("POST")),
  coverage: (clusterId: string) => apiRequest<LogCoverage>(`/api/v1/logs/coverage?cluster_id=${encodeURIComponent(clusterId)}`),
  history: (clusterId: string, namespace: string, pod: string, opts: { container?: string; last: HistoryRange; limit: number }) => {
    const params = new URLSearchParams({ cluster_id: clusterId, namespace, pod, last: opts.last, limit: String(opts.limit) });
    if (opts.container) params.set("container", opts.container);
    return apiRequest<StoredLogs>(`/api/v1/logs/history?${params}`);
  },
};
