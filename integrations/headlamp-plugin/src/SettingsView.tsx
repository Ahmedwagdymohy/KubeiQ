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

// The plugin's settings: KubeiQ's address, the token, and which cluster is which.

import { K8s } from '@kinvolk/headlamp-plugin/lib';
import { NameValueTable } from '@kinvolk/headlamp-plugin/lib/CommonComponents';
import Alert from '@mui/material/Alert';
import Box from '@mui/material/Box';
import Button from '@mui/material/Button';
import MenuItem from '@mui/material/MenuItem';
import TextField from '@mui/material/TextField';
import Typography from '@mui/material/Typography';
import React from 'react';
import {
  connectionOf,
  forget,
  isPlainHttp,
  looksLikeToken,
  normalizeAddress,
  TOKEN_PREFIX,
  whoAmI,
} from './api';
import { matchCluster } from './mapping';
import { Settings, useKubeiqClusters } from './store';

interface Props {
  data?: Settings;
  onDataChange?: (data: Settings) => void;
}

const AUTO = '';

type Test = { state: 'idle' | 'running' } | { state: 'ok' | 'failed'; message: string };

export default function SettingsView({ data, onDataChange }: Props) {
  const settings = data ?? {};
  const [test, setTest] = React.useState<Test>({ state: 'idle' });
  // The cluster list follows the last address and token that were tested, not every keystroke.
  const [tested, setTested] = React.useState(() => connectionOf(settings.address, settings.token));
  const { clusters, error } = useKubeiqClusters(tested);
  const headlampClusters = Object.keys(K8s.useClustersConf() ?? {}).sort();

  function change(patch: Partial<Settings>) {
    onDataChange?.({ ...settings, ...patch });
    forget();
    setTest({ state: 'idle' });
  }

  function choose(headlampCluster: string, clusterId: string) {
    const next = { ...(settings.clusters ?? {}) };
    if (clusterId === AUTO) {
      delete next[headlampCluster];
    } else {
      next[headlampCluster] = clusterId;
    }
    change({ clusters: next });
  }

  const address = (settings.address ?? '').trim();
  const token = (settings.token ?? '').trim();
  const origin = normalizeAddress(address);
  const addressError = address && !origin ? 'Enter an address that starts with https://' : '';
  const tokenError =
    token && !looksLikeToken(token)
      ? `Enter a personal API token. It starts with ${TOKEN_PREFIX}`
      : '';
  const connection = connectionOf(address, token);

  async function runTest() {
    if (!connection) {
      return;
    }
    setTest({ state: 'running' });
    forget();
    try {
      const me = await whoAmI(connection);
      setTested(connection);
      setTest({
        state: 'ok',
        message:
          me.role === 'admin'
            ? `Connected as ${me.username}, an admin. A token of a viewer shows the same and exposes less.`
            : `Connected as ${me.username}.`,
      });
    } catch (e) {
      setTest({
        state: 'failed',
        message: e instanceof Error ? e.message : 'Could not reach KubeiQ.',
      });
    }
  }

  const rows = [
    {
      name: 'KubeiQ address',
      value: (
        <TextField
          fullWidth
          size="small"
          variant="outlined"
          placeholder="https://kubeiq.example.com"
          value={settings.address ?? ''}
          onChange={e => change({ address: e.target.value })}
          error={!!addressError}
          helperText={
            addressError ||
            (origin && isPlainHttp(origin)
              ? 'Over plain http the token can be read on the network. Use https.'
              : 'Where you open KubeiQ in the browser.')
          }
          inputProps={{ 'aria-label': 'KubeiQ address', spellCheck: false }}
        />
      ),
    },
    {
      name: 'API token',
      value: (
        <TextField
          fullWidth
          size="small"
          variant="outlined"
          type="password"
          autoComplete="off"
          placeholder={`${TOKEN_PREFIX}…`}
          value={settings.token ?? ''}
          onChange={e => change({ token: e.target.value })}
          error={!!tokenError}
          helperText={
            tokenError ||
            'From KubeiQ, Settings › API Tokens. It only reads. Headlamp keeps it in this ' +
              "browser's local storage, not encrypted: use a token of a viewer, with the " +
              'shortest expiry.'
          }
          inputProps={{ 'aria-label': 'API token', spellCheck: false }}
        />
      ),
    },
    {
      name: 'Connection',
      value: (
        <Box sx={{ display: 'flex', alignItems: 'center', gap: 2, flexWrap: 'wrap' }}>
          <Button
            variant="outlined"
            size="small"
            onClick={runTest}
            disabled={!connection || test.state === 'running'}
          >
            {test.state === 'running' ? 'Testing…' : 'Test'}
          </Button>
          {(test.state === 'ok' || test.state === 'failed') && (
            <Alert severity={test.state === 'ok' ? 'success' : 'error'} sx={{ py: 0 }}>
              {test.message}
            </Alert>
          )}
        </Box>
      ),
    },
    ...headlampClusters.map(name => {
      const auto = matchCluster(name, clusters, null);
      const autoName = clusters.find(c => c.id === auto.clusterId)?.name;
      const chosen = settings.clusters?.[name] ?? AUTO;
      const known = chosen === AUTO || clusters.some(c => c.id === chosen);
      return {
        name: `Cluster ${name}`,
        value: (
          <TextField
            select
            fullWidth
            size="small"
            variant="outlined"
            value={chosen}
            onChange={e => choose(name, e.target.value)}
            inputProps={{ 'aria-label': `KubeiQ cluster for ${name}` }}
          >
            <MenuItem value={AUTO}>
              {autoName
                ? `By name: ${autoName}`
                : auto.how === 'ambiguous'
                ? 'By name: more than one match, choose one'
                : 'By name: no match'}
            </MenuItem>
            {!known && <MenuItem value={chosen}>{chosen}</MenuItem>}
            {clusters.map(c => (
              <MenuItem key={c.id} value={c.id}>
                {c.name}
              </MenuItem>
            ))}
          </TextField>
        ),
      };
    }),
  ];

  return (
    <Box sx={{ maxWidth: 760 }}>
      <NameValueTable rows={rows} />
      {error && (
        <Typography variant="body2" color="error" sx={{ pt: 1 }}>
          {error}
        </Typography>
      )}
      <Typography variant="body2" color="text.secondary" sx={{ pt: 2 }}>
        The plugin reads from KubeiQ and changes nothing, in KubeiQ or in a cluster. Select Save to
        keep these settings.
      </Typography>
    </Box>
  );
}
