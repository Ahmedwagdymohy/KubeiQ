/*
 * Copyright 2026 The KubeiQ Authors
 *
 * Licensed under the Apache License, Version 2.0 (the "License");
 * you may not use this file except in compliance with the License.
 * You may obtain a copy of the License at
 *
 * http://www.apache.org/licenses/LICENSE-2.0
 *
 * Unless required by applicable law or agreed to in writing, software
 * distributed under the License is distributed on an "AS IS" BASIS,
 * WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
 * See the License for the specific language governing permissions and
 * limitations under the License.
 */

// The only code that talks to KubeiQ. Every call is a GET with a personal API token, which
// KubeiQ treats as read-only (its ADR 0018). Nothing here talks to a cluster.

/** Prefix of KubeiQ's personal API tokens. Anything else (the master key, say) is never sent. */
export const TOKEN_PREFIX = 'kiqpat_';
const TIMEOUT_MS = 20000;
const CACHE_MS = 30000;
const MAX_MESSAGE = 300;
const MAX_CACHED = 200;

export interface Connection {
  /** KubeiQ's address, already normalized by {@link normalizeAddress}. */
  address: string;
  token: string;
}

export interface KubeiqCluster {
  id: string;
  /** The name shown in KubeiQ (an admin may have renamed it). */
  name: string;
  /** The name in its source: the kubeconfig context, the GKE cluster. */
  context: string;
}

export interface Incident {
  id: string;
  cluster_id: string;
  namespace: string | null;
  /** A workload reference such as "Deployment/shop/payment". */
  workload: string;
  type: string;
  severity: string;
  title: string;
  root_cause: string;
  /** The first fix command, when KubeiQ has one. Shown as text, never run. */
  command: string | null;
  status: 'open' | 'resolved';
  first_seen: string;
  last_seen: string;
  recurrence: number;
}

export interface UnhealthyWorkload {
  ref: string;
  kind: string;
  namespace: string;
  name: string;
  status: 'failing' | 'degraded';
  problem: string;
  reason: string;
  since: string | null;
}

export interface WorkloadHealth {
  cluster_id: string;
  unhealthy: UnhealthyWorkload[];
  checked_at: string;
}

export interface Me {
  username: string;
  role: 'admin' | 'user';
}

/** A failure with a sentence that is safe and useful to show. */
export class KubeiqError extends Error {
  status?: number;

  constructor(message: string, status?: number) {
    super(message);
    this.name = 'KubeiqError';
    this.status = status;
  }
}

/**
 * KubeiQ's address as the plugin uses it: http or https only, no path, query or credentials.
 *
 * @returns The origin, or null when the text is not a usable address.
 */
export function normalizeAddress(text: string | undefined | null): string | null {
  const trimmed = (text ?? '').trim();
  if (!trimmed) {
    return null;
  }
  let url: URL;
  try {
    url = new URL(trimmed);
  } catch {
    return null;
  }
  if ((url.protocol !== 'https:' && url.protocol !== 'http:') || url.username || url.password) {
    return null;
  }
  return url.origin;
}

/** True when the token would travel in clear text to a machine other than this one. */
export function isPlainHttp(address: string): boolean {
  const url = new URL(address);
  const local = ['localhost', '127.0.0.1', '[::1]'].includes(url.hostname);
  return url.protocol === 'http:' && !local;
}

export function looksLikeToken(token: string | undefined | null): boolean {
  return /^kiqpat_[A-Za-z0-9_-]{20,}$/.test((token ?? '').trim());
}

/**
 * The connection from what the settings hold, or null when it is not usable yet.
 */
export function connectionOf(
  address: string | undefined | null,
  token: string | undefined | null
): Connection | null {
  const origin = normalizeAddress(address);
  if (!origin || !looksLikeToken(token)) {
    return null;
  }
  return { address: origin, token: (token as string).trim() };
}

function clip(text: string): string {
  return text.length > MAX_MESSAGE ? `${text.slice(0, MAX_MESSAGE)}…` : text;
}

async function messageOf(response: Response): Promise<string> {
  let detail = '';
  try {
    const body = await response.json();
    if (typeof body?.detail === 'string') {
      detail = clip(body.detail);
    }
  } catch {
    // Not JSON: fall through to the sentence for the status.
  }
  if (response.status === 401) {
    return detail || 'KubeiQ did not accept the API token. It may have expired or been revoked.';
  }
  if (response.status === 403) {
    return detail || 'Your KubeiQ user may not read this.';
  }
  if (response.status === 404) {
    return detail || 'KubeiQ does not know this cluster.';
  }
  return detail || `KubeiQ answered with an error (${response.status}).`;
}

type Fetch = typeof fetch;

/**
 * One GET to KubeiQ's API.
 *
 * Cookies are never sent, and a redirect is an error: the token goes to the address the user
 * typed and nowhere else.
 */
export async function get<T>(
  connection: Connection,
  path: string,
  params: Record<string, string | undefined> = {},
  fetcher: Fetch = fetch
): Promise<T> {
  const url = new URL(`/api/v1${path}`, connection.address);
  for (const [key, value] of Object.entries(params)) {
    if (value !== undefined) {
      url.searchParams.set(key, value);
    }
  }
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), TIMEOUT_MS);
  let response: Response;
  try {
    response = await fetcher(url.toString(), {
      method: 'GET',
      headers: { Authorization: `Bearer ${connection.token}`, Accept: 'application/json' },
      credentials: 'omit',
      redirect: 'error',
      cache: 'no-store',
      referrerPolicy: 'no-referrer',
      signal: controller.signal,
    });
  } catch {
    if (controller.signal.aborted) {
      throw new KubeiqError('KubeiQ took too long to answer. Try again in a moment.');
    }
    // The browser gives no reason: unreachable, a redirect, or the origin is not allowed.
    throw new KubeiqError(
      `Could not reach KubeiQ at ${connection.address}. Check the address, and that KubeiQ ` +
        'allows this page (KUBEIQ_CORS_ORIGINS).'
    );
  } finally {
    clearTimeout(timer);
  }
  if (!response.ok) {
    throw new KubeiqError(await messageOf(response), response.status);
  }
  try {
    return (await response.json()) as T;
  } catch {
    throw new KubeiqError('KubeiQ sent an answer this plugin cannot read. Check the address.');
  }
}

// Several sections ask the same thing at once (a pod view re-renders often); one request
// serves them, and its answer for 30 seconds.
const cache = new Map<string, { at: number; value: Promise<unknown> }>();

function cached<T>(connection: Connection, key: string, load: () => Promise<T>): Promise<T> {
  const full = `${connection.address}\n${connection.token.slice(-8)}\n${key}`;
  const hit = cache.get(full);
  if (hit && Date.now() - hit.at < CACHE_MS) {
    return hit.value as Promise<T>;
  }
  if (cache.size >= MAX_CACHED) {
    cache.clear(); // a long session across many namespaces: start over, do not grow
  }
  const value = load();
  cache.set(full, { at: Date.now(), value });
  value.catch(() => {
    if (cache.get(full)?.value === value) {
      cache.delete(full); // a failure is asked again next time
    }
  });
  return value;
}

/** Forget every cached answer, e.g. after the settings change. */
export function forget(): void {
  cache.clear();
}

export function whoAmI(connection: Connection, fetcher?: Fetch): Promise<Me> {
  return get<Me>(connection, '/auth/me', {}, fetcher);
}

export function listClusters(connection: Connection, fetcher?: Fetch): Promise<KubeiqCluster[]> {
  return cached(connection, 'clusters', async () => {
    const rows = await get<KubeiqCluster[]>(
      connection,
      '/clusters',
      { check: 'false' }, // names only: do not make KubeiQ probe every cluster
      fetcher
    );
    return (Array.isArray(rows) ? rows : []).map(c => ({
      id: String(c.id),
      name: String(c.name ?? c.id),
      context: String(c.context ?? c.name ?? c.id),
    }));
  });
}

/** The incidents KubeiQ's Watch has open for a cluster, within what the token's user may read. */
export function openIncidents(
  connection: Connection,
  clusterId: string,
  fetcher?: Fetch
): Promise<Incident[]> {
  return cached(connection, `incidents ${clusterId}`, async () => {
    const rows = await get<Incident[]>(
      connection,
      '/incidents',
      { status: 'open', cluster_id: clusterId, limit: '500' },
      fetcher
    );
    return Array.isArray(rows) ? rows : [];
  });
}

/** What is failing in a namespace right now, from the same rules, for what Watch has not seen yet. */
export function namespaceHealth(
  connection: Connection,
  clusterId: string,
  namespace: string,
  fetcher?: Fetch
): Promise<WorkloadHealth> {
  return cached(connection, `health ${clusterId} ${namespace}`, () =>
    get<WorkloadHealth>(
      connection,
      '/fleet/health',
      { cluster_id: clusterId, namespace: namespace },
      fetcher
    )
  );
}
