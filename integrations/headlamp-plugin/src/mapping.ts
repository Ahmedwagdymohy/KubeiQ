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

// Pure helpers: which KubeiQ cluster a Headlamp cluster is, which workload an object belongs to,
// and where its page in KubeiQ is. No network, no Headlamp imports, so they are easy to test.

import type { Incident, KubeiqCluster, UnhealthyWorkload } from './api';

/**
 * Kinds that run something. Their details view always has the KubeiQ section; any other
 * namespaced object (a Service, an Ingress, a Certificate) gets it only while KubeiQ has an
 * incident open for it.
 */
export const WORKLOAD_KINDS = ['Pod', 'Deployment', 'StatefulSet', 'DaemonSet', 'Job', 'CronJob'];

export function isWorkload(kind: string | undefined | null): boolean {
  return !!kind && WORKLOAD_KINDS.includes(kind);
}

export type Match =
  | { clusterId: string; how: 'manual' | 'name' }
  | { clusterId: null; how: 'none' | 'ambiguous' };

/**
 * The KubeiQ cluster for a Headlamp cluster.
 *
 * A manual choice wins. Otherwise the Headlamp name must equal exactly one KubeiQ cluster's id,
 * name or original context name; upper and lower case are only ignored when nothing matches
 * exactly. Two candidates are no match: showing another cluster's diagnosis would be worse
 * than showing none.
 */
export function matchCluster(
  headlampCluster: string,
  clusters: KubeiqCluster[],
  manual: Record<string, string> | undefined | null
): Match {
  // Own-property check: a cluster named "constructor" must not find Object.prototype.
  const chosen =
    manual && Object.prototype.hasOwnProperty.call(manual, headlampCluster)
      ? manual[headlampCluster]
      : undefined;
  if (typeof chosen === 'string' && chosen) {
    return { clusterId: chosen, how: 'manual' };
  }
  const names = (c: KubeiqCluster) => [c.id, c.name, c.context];
  let found = clusters.filter(c => names(c).includes(headlampCluster));
  if (found.length === 0) {
    const wanted = headlampCluster.toLowerCase();
    found = clusters.filter(c => names(c).some(n => n.toLowerCase() === wanted));
  }
  if (found.length === 1) {
    return { clusterId: found[0].id, how: 'name' };
  }
  return { clusterId: null, how: found.length > 1 ? 'ambiguous' : 'none' };
}

/** The parts of a Kubernetes object this plugin reads. */
export interface ObjectLike {
  kind?: string;
  metadata?: {
    name?: string;
    namespace?: string;
    labels?: Record<string, string>;
    ownerReferences?: { kind?: string; name?: string; controller?: boolean }[];
  };
}

function ref(kind: string, namespace: string, name: string): string {
  return `${kind}/${namespace}/${name}`;
}

/**
 * The references KubeiQ may file this object's problem under, most specific owner first.
 *
 * KubeiQ names a problem after the workload: a pod of a Deployment is "Deployment/ns/name"
 * (through the ReplicaSet and the pod-template-hash label, as KubeiQ does), a Job's pod is the
 * Job, a bare pod is itself. Any other namespaced object is itself. Cluster-wide objects have
 * no reference here.
 */
export function workloadRefs(object: ObjectLike | undefined | null): string[] {
  const kind = object?.kind;
  const name = object?.metadata?.name;
  const namespace = object?.metadata?.namespace;
  // A "/" would make another reference out of it. Kubernetes names have none.
  if (!kind || !name || !namespace || [kind, name, namespace].some(part => part.includes('/'))) {
    return [];
  }
  const own = ref(kind, namespace, name);
  if (kind !== 'Pod') {
    return [own];
  }
  const owners = object?.metadata?.ownerReferences ?? [];
  const owner = owners.find(o => o.controller) ?? owners[0];
  if (!owner?.kind || !owner.name) {
    return [own];
  }
  const hash = object?.metadata?.labels?.['pod-template-hash'];
  if (owner.kind === 'ReplicaSet' && hash && owner.name.endsWith(`-${hash}`)) {
    const deployment = owner.name.slice(0, -(hash.length + 1));
    return [ref('Deployment', namespace, deployment), own];
  }
  return [ref(owner.kind, namespace, owner.name), own];
}

/** The open incident for one of these references, the first reference winning. */
export function incidentFor(incidents: Incident[], refs: string[]): Incident | null {
  for (const wanted of refs) {
    const found = incidents.find(i => i.status === 'open' && i.workload === wanted);
    if (found) {
      return found;
    }
  }
  return null;
}

export function unhealthyFor(
  unhealthy: UnhealthyWorkload[],
  refs: string[]
): UnhealthyWorkload | null {
  for (const wanted of refs) {
    const found = unhealthy.find(w => w.ref === wanted);
    if (found) {
      return found;
    }
  }
  return null;
}

/** "Deployment/shop/payment" as its parts, or null for a node or cluster-level reference. */
export function parseRef(text: string): { kind: string; namespace: string; name: string } | null {
  const parts = text.split('/');
  if (parts.length !== 3 || parts.some(p => !p)) {
    return null;
  }
  return { kind: parts[0], namespace: parts[1], name: parts[2] };
}

/**
 * Cluster Doctor in KubeiQ, focused on one workload. Opening it starts a scan of the namespace
 * and shows this workload's full diagnosis.
 */
export function doctorUrl(address: string, clusterId: string, workloadRef?: string): string {
  const url = new URL('/doctor', address);
  url.searchParams.set('cluster', clusterId);
  const parts = workloadRef ? parseRef(workloadRef) : null;
  if (parts && workloadRef) {
    url.searchParams.set('namespace', parts.namespace);
    url.searchParams.set('focus', workloadRef);
  }
  return url.toString();
}

/** "3 hours ago", in the reader's language. Empty for a date that cannot be read. */
export function timeAgo(iso: string | null | undefined, now: number = Date.now()): string {
  const then = iso ? Date.parse(iso) : NaN;
  if (Number.isNaN(then)) {
    return '';
  }
  const seconds = Math.max(0, Math.round((now - then) / 1000));
  const steps: [number, Intl.RelativeTimeFormatUnit][] = [
    [60, 'second'],
    [60, 'minute'],
    [24, 'hour'],
    [Number.POSITIVE_INFINITY, 'day'],
  ];
  let value = seconds;
  for (const [size, unit] of steps) {
    if (value < size) {
      return new Intl.RelativeTimeFormat(undefined, { numeric: 'always' }).format(-value, unit);
    }
    value = Math.floor(value / size);
  }
  return '';
}

/** How Watch words a repeat: "Second time in 7 days". Empty for the first time. */
export function recurrenceText(count: number): string {
  if (!Number.isFinite(count) || count < 2) {
    return '';
  }
  const words: Record<number, string> = { 2: 'Second', 3: 'Third', 4: 'Fourth', 5: 'Fifth' };
  return `${words[count] ?? `${count}th`} time in 7 days`;
}
