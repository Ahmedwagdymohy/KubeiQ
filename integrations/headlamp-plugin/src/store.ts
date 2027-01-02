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

// What the plugin keeps, and the hooks the views read KubeiQ through.

import { ConfigStore } from '@kinvolk/headlamp-plugin/lib';
import React from 'react';
import {
  Connection,
  connectionOf,
  Incident,
  KubeiqCluster,
  listClusters,
  namespaceHealth,
  openIncidents,
  UnhealthyWorkload,
} from './api';
import { incidentFor, matchCluster, unhealthyFor } from './mapping';

/** The plugin's name in Headlamp: must equal "name" in package.json. */
export const PLUGIN_NAME = 'kubeiq';

/**
 * Headlamp keeps plugin settings in the browser's local storage, in clear text. That is why the
 * token must be a read-only personal token of a viewer, and never the master key.
 */
export interface Settings {
  address?: string;
  token?: string;
  /** Headlamp cluster name to KubeiQ cluster id, for clusters whose names differ. */
  clusters?: Record<string, string>;
}

export const store = new ConfigStore<Settings>(PLUGIN_NAME);
const useStored = store.useConfig();

export function useSettings(): Settings {
  return useStored() ?? {};
}

export function useConnection(): Connection | null {
  const { address, token } = useSettings();
  return React.useMemo(() => connectionOf(address, token), [address, token]);
}

export type Loaded<T> =
  | { state: 'setup' } // no address or token yet
  | { state: 'loading' }
  | { state: 'unmatched'; how: 'none' | 'ambiguous' }
  | { state: 'error'; message: string }
  | { state: 'ready'; connection: Connection; clusterId: string; value: T };

function messageOf(error: unknown): string {
  return error instanceof Error && error.message ? error.message : 'Could not read from KubeiQ.';
}

/**
 * Runs `load` for the KubeiQ cluster matching a Headlamp cluster, and again when `key` changes.
 * An answer that arrives after the view moved on is dropped.
 */
function useKubeiq<T>(
  headlampCluster: string | null | undefined,
  key: string,
  load: (connection: Connection, clusterId: string) => Promise<T>
): Loaded<T> {
  const connection = useConnection();
  const manual = useSettings().clusters;
  const [result, setResult] = React.useState<Loaded<T>>({ state: 'loading' });
  const loadRef = React.useRef(load);
  loadRef.current = load;

  React.useEffect(() => {
    if (!connection) {
      setResult({ state: 'setup' });
      return;
    }
    if (!headlampCluster) {
      setResult({ state: 'unmatched', how: 'none' });
      return;
    }
    let current = true;
    setResult({ state: 'loading' });
    (async () => {
      // A manual choice needs no list: the token's user may not even see the other clusters.
      let match = matchCluster(headlampCluster, [], manual);
      if (!match.clusterId) {
        match = matchCluster(headlampCluster, await listClusters(connection), manual);
      }
      if (!match.clusterId) {
        return { state: 'unmatched', how: match.how } as Loaded<T>;
      }
      const value = await loadRef.current(connection, match.clusterId);
      return { state: 'ready', connection, clusterId: match.clusterId, value } as Loaded<T>;
    })()
      .catch((error: unknown): Loaded<T> => ({ state: 'error', message: messageOf(error) }))
      .then(next => {
        if (current) {
          setResult(next);
        }
      });
    return () => {
      current = false;
    };
  }, [connection, headlampCluster, manual, key]);

  return result;
}

export type Diagnosis =
  | { kind: 'incident'; incident: Incident }
  // Seen right now by KubeiQ's rules, but Watch has not recorded it yet (or is turned off).
  | { kind: 'unhealthy'; workload: UnhealthyWorkload }
  | { kind: 'healthy' };

/**
 * KubeiQ's view of one object: its open incident, else, when `live`, what the rules see right
 * now in its namespace. Without `live` only the incidents are read, which costs KubeiQ no look
 * at the cluster.
 */
export function useDiagnosis(
  headlampCluster: string | null | undefined,
  namespace: string | undefined,
  refs: string[],
  live: boolean
): Loaded<Diagnosis> {
  const key = `${refs.join(' ')} ${live}`;
  return useKubeiq<Diagnosis>(headlampCluster, key, async (connection, clusterId) => {
    const incident = incidentFor(await openIncidents(connection, clusterId), refs);
    if (incident) {
      return { kind: 'incident', incident };
    }
    if (!namespace || !live) {
      return { kind: 'healthy' };
    }
    const health = await namespaceHealth(connection, clusterId, namespace);
    const workload = unhealthyFor(health.unhealthy ?? [], refs);
    return workload ? { kind: 'unhealthy', workload } : { kind: 'healthy' };
  });
}

/** Every incident Watch has open for a cluster. */
export function useOpenIncidents(headlampCluster: string | null | undefined): Loaded<Incident[]> {
  return useKubeiq<Incident[]>(headlampCluster, 'incidents', openIncidents);
}

/** KubeiQ's clusters for the settings page, for a connection that is still being typed. */
export function useKubeiqClusters(connection: Connection | null): {
  clusters: KubeiqCluster[];
  error: string;
} {
  const [state, setState] = React.useState<{ clusters: KubeiqCluster[]; error: string }>({
    clusters: [],
    error: '',
  });
  React.useEffect(() => {
    if (!connection) {
      setState({ clusters: [], error: '' });
      return;
    }
    let current = true;
    listClusters(connection)
      .then(clusters => current && setState({ clusters, error: '' }))
      .catch((error: unknown) => current && setState({ clusters: [], error: messageOf(error) }));
    return () => {
      current = false;
    };
  }, [connection]);
  return state;
}
