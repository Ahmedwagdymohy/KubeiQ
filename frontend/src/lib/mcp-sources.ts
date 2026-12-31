import { json, request } from "@/lib/api";

/** A tool an outside MCP server offers. ``seen`` names it exactly as it was shown. */
export type McpSourceTool = {
  name: string;
  description: string;
  arguments: string[];
  read_only: boolean;
  allowed: boolean;
  /** It was allowed, then the server changed it. */
  changed: boolean;
  seen: string;
};

/** What the AI may put in a call: names and times only, or any text read in a cluster. */
export type McpArgumentMode = "identifiers" | "text";

export type McpSource = {
  id: string;
  name: string;
  url: string;
  /** Names of the saved headers. Their values are never returned. */
  header_names: string[];
  enabled: boolean;
  argument_mode: McpArgumentMode;
  checked_at: string | null;
  problem: string | null;
  tools: McpSourceTool[];
};

export type McpSourceIn = {
  name: string;
  url: string;
  /** Left out: keep what is saved. Empty: remove them. */
  headers?: Record<string, string>;
  enabled: boolean;
  /** Left out: keep what is saved. A new server gets "identifiers". */
  argument_mode?: McpArgumentMode;
};

const BASE = "/api/v1/settings/mcp-sources";

export const mcpSources = {
  list: () => request<McpSource[]>(BASE),
  add: (body: McpSourceIn) => request<McpSource>(BASE, json("POST", body)),
  edit: (id: string, body: McpSourceIn) => request<McpSource>(`${BASE}/${id}`, json("PUT", body)),
  remove: (id: string) => request<void>(`${BASE}/${id}`, json("DELETE")),
  refresh: (id: string) => request<McpSource>(`${BASE}/${id}/refresh`, json("POST")),
  allow: (id: string, allowed: Record<string, string>) => request<McpSource>(`${BASE}/${id}/tools`, json("PUT", { allowed })),
};
