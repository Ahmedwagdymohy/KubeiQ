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

import type { Incident, KubeiqCluster } from './api';
import {
  doctorUrl,
  incidentFor,
  isWorkload,
  matchCluster,
  parseRef,
  recurrenceText,
  timeAgo,
  unhealthyFor,
  workloadRefs,
} from './mapping';

const clusters: KubeiqCluster[] = [
  { id: 'kubeconfig:kind-dev', name: 'Dev', context: 'kind-dev' },
  { id: 'gke:prod', name: 'Production', context: 'gke_acme_europe_prod' },
  { id: 'agent:edge', name: 'edge', context: 'edge' },
];

describe('matchCluster', () => {
  it('matches the id, the name shown in KubeiQ or the original context name', () => {
    expect(matchCluster('gke:prod', clusters, {})).toEqual({ clusterId: 'gke:prod', how: 'name' });
    expect(matchCluster('Production', clusters, {}).clusterId).toBe('gke:prod');
    expect(matchCluster('kind-dev', clusters, {}).clusterId).toBe('kubeconfig:kind-dev');
  });

  it('ignores case only when nothing matches exactly', () => {
    expect(matchCluster('production', clusters, {}).clusterId).toBe('gke:prod');
    const twins = [
      { id: '1', name: 'Prod', context: 'a' },
      { id: '2', name: 'prod', context: 'b' },
    ];
    expect(matchCluster('prod', twins, {}).clusterId).toBe('2');
    expect(matchCluster('PROD', twins, {})).toEqual({ clusterId: null, how: 'ambiguous' });
  });

  it('refuses to guess between two candidates', () => {
    const twins = [
      { id: '1', name: 'prod', context: 'a' },
      { id: '2', name: 'other', context: 'prod' },
    ];
    expect(matchCluster('prod', twins, null)).toEqual({ clusterId: null, how: 'ambiguous' });
  });

  it('says when there is no match', () => {
    expect(matchCluster('minikube', clusters, undefined)).toEqual({ clusterId: null, how: 'none' });
    expect(matchCluster('minikube', [], {})).toEqual({ clusterId: null, how: 'none' });
  });

  it('lets a manual choice win, also for a cluster the list does not hold', () => {
    const manual = { minikube: 'agent:edge', 'kind-dev': 'gke:prod', gone: 'kubeconfig:gone' };
    expect(matchCluster('minikube', clusters, manual)).toEqual({
      clusterId: 'agent:edge',
      how: 'manual',
    });
    expect(matchCluster('kind-dev', clusters, manual).clusterId).toBe('gke:prod');
    expect(matchCluster('gone', [], manual).clusterId).toBe('kubeconfig:gone');
  });

  it('is not fooled by names that objects already have', () => {
    expect(matchCluster('constructor', clusters, {})).toEqual({ clusterId: null, how: 'none' });
    expect(matchCluster('__proto__', clusters, {})).toEqual({ clusterId: null, how: 'none' });
  });
});

describe('workloadRefs', () => {
  it('names a controller by itself', () => {
    for (const kind of ['Deployment', 'StatefulSet', 'DaemonSet', 'Job', 'CronJob']) {
      expect(workloadRefs({ kind, metadata: { name: 'payment', namespace: 'shop' } })).toEqual([
        `${kind}/shop/payment`,
      ]);
    }
  });

  it("finds a pod's Deployment through the ReplicaSet and the template hash", () => {
    const pod = {
      kind: 'Pod',
      metadata: {
        name: 'payment-7d9f8c6b5-x2k4q',
        namespace: 'shop',
        labels: { 'pod-template-hash': '7d9f8c6b5' },
        ownerReferences: [{ kind: 'ReplicaSet', name: 'payment-7d9f8c6b5', controller: true }],
      },
    };
    expect(workloadRefs(pod)).toEqual([
      'Deployment/shop/payment',
      'Pod/shop/payment-7d9f8c6b5-x2k4q',
    ]);
  });

  it('keeps a ReplicaSet nobody owns as it is', () => {
    const pod = {
      kind: 'Pod',
      metadata: {
        name: 'rs-abc',
        namespace: 'shop',
        ownerReferences: [{ kind: 'ReplicaSet', name: 'rs', controller: true }],
      },
    };
    expect(workloadRefs(pod)[0]).toBe('ReplicaSet/shop/rs');
  });

  it('names the pod of a StatefulSet, DaemonSet or Job after its owner', () => {
    const pod = (kind: string) => ({
      kind: 'Pod',
      metadata: {
        name: 'db-0',
        namespace: 'shop',
        ownerReferences: [
          { kind: 'Other', name: 'x' },
          { kind, name: 'db', controller: true },
        ],
      },
    });
    expect(workloadRefs(pod('StatefulSet'))).toEqual(['StatefulSet/shop/db', 'Pod/shop/db-0']);
    expect(workloadRefs(pod('Job'))[0]).toBe('Job/shop/db');
  });

  it('names a bare pod by itself', () => {
    expect(workloadRefs({ kind: 'Pod', metadata: { name: 'debug', namespace: 'shop' } })).toEqual([
      'Pod/shop/debug',
    ]);
  });

  it('names any other namespaced object by itself', () => {
    expect(
      workloadRefs({ kind: 'Service', metadata: { name: 'checkout', namespace: 'shop' } })
    ).toEqual(['Service/shop/checkout']);
    expect(isWorkload('Service')).toBe(false);
    expect(isWorkload('Deployment')).toBe(true);
    expect(isWorkload(undefined)).toBe(false);
  });

  it('has nothing for cluster-wide and incomplete objects', () => {
    expect(workloadRefs({ kind: 'Node', metadata: { name: 'worker-1' } })).toEqual([]);
    expect(workloadRefs({ kind: 'Pod', metadata: { name: 'a' } })).toEqual([]);
    expect(workloadRefs({ kind: 'Pod', metadata: { name: 'a/b', namespace: 'c' } })).toEqual([]);
    expect(workloadRefs(undefined)).toEqual([]);
  });
});

function incident(workload: string, status: 'open' | 'resolved' = 'open'): Incident {
  return {
    id: workload,
    cluster_id: 'c1',
    namespace: 'shop',
    workload,
    type: 'CrashLoopBackOff',
    severity: 'critical',
    title: 'Crash loop',
    root_cause: 'Missing DATABASE_URL',
    command: null,
    status,
    first_seen: '2026-12-31T09:00:00Z',
    last_seen: '2026-12-31T09:05:00Z',
    recurrence: 1,
  };
}

describe('incidentFor', () => {
  it('prefers the owning workload, then the pod itself', () => {
    const all = [incident('Pod/shop/payment-1'), incident('Deployment/shop/payment')];
    expect(incidentFor(all, ['Deployment/shop/payment', 'Pod/shop/payment-1'])?.workload).toBe(
      'Deployment/shop/payment'
    );
    expect(incidentFor(all, ['Deployment/shop/cart', 'Pod/shop/payment-1'])?.workload).toBe(
      'Pod/shop/payment-1'
    );
  });

  it('ignores other workloads and resolved incidents', () => {
    expect(incidentFor([incident('Deployment/shop/cart')], ['Deployment/shop/payment'])).toBeNull();
    expect(
      incidentFor([incident('Deployment/shop/payment', 'resolved')], ['Deployment/shop/payment'])
    ).toBeNull();
    // The same name in another namespace is another workload.
    expect(
      incidentFor([incident('Deployment/pay/payment')], ['Deployment/shop/payment'])
    ).toBeNull();
  });
});

describe('unhealthyFor', () => {
  it('finds the workload by reference', () => {
    const w = {
      ref: 'Deployment/shop/payment',
      kind: 'Deployment',
      namespace: 'shop',
      name: 'payment',
      status: 'failing' as const,
      problem: 'ImagePullBackOff',
      reason: 'Tag not found',
      since: null,
    };
    expect(unhealthyFor([w], ['Deployment/shop/payment'])).toBe(w);
    expect(unhealthyFor([w], ['Deployment/shop/cart'])).toBeNull();
  });
});

describe('parseRef and doctorUrl', () => {
  it('reads a workload reference', () => {
    expect(parseRef('Deployment/shop/payment')).toEqual({
      kind: 'Deployment',
      namespace: 'shop',
      name: 'payment',
    });
    expect(parseRef('Node/worker-1')).toBeNull();
    expect(parseRef('a//b')).toBeNull();
  });

  it('links to Cluster Doctor focused on the workload, with everything encoded', () => {
    const url = new URL(
      doctorUrl('https://kubeiq.example.com', 'gke:prod & more', 'Deployment/shop/payment')
    );
    expect(url.origin).toBe('https://kubeiq.example.com');
    expect(url.pathname).toBe('/doctor');
    expect(url.searchParams.get('cluster')).toBe('gke:prod & more');
    expect(url.searchParams.get('namespace')).toBe('shop');
    expect(url.searchParams.get('focus')).toBe('Deployment/shop/payment');
  });

  it('links to the cluster when there is no workload', () => {
    const url = new URL(doctorUrl('https://kubeiq.example.com', 'c1', 'Node/worker-1'));
    expect([...url.searchParams.keys()]).toEqual(['cluster']);
  });
});

describe('timeAgo and recurrenceText', () => {
  const now = Date.parse('2026-12-31T12:00:00Z');

  it('words how long ago something started', () => {
    expect(timeAgo('2026-12-31T11:59:30Z', now)).toContain('30');
    expect(timeAgo('2026-12-31T11:15:00Z', now)).toContain('45');
    expect(timeAgo('2026-12-31T09:00:00Z', now)).toContain('3');
    expect(timeAgo('2026-12-25T12:00:00Z', now)).toContain('6');
  });

  it('is empty for a missing or unreadable date, and never in the future', () => {
    expect(timeAgo(null, now)).toBe('');
    expect(timeAgo('yesterday-ish', now)).toBe('');
    expect(timeAgo('2027-01-01T00:00:00Z', now)).toContain('0');
  });

  it('words a repeat like KubeiQ does', () => {
    expect(recurrenceText(1)).toBe('');
    expect(recurrenceText(2)).toBe('Second time in 7 days');
    expect(recurrenceText(5)).toBe('Fifth time in 7 days');
    expect(recurrenceText(9)).toBe('9th time in 7 days');
  });
});
