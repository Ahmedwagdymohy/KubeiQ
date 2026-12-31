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

// Small pieces the section and the incidents page share. Everything from KubeiQ is rendered as
// text by React; nothing here sets HTML.

import { Icon } from '@iconify/react';
import { Link as HeadlampLink, StatusLabel } from '@kinvolk/headlamp-plugin/lib/CommonComponents';
import Box from '@mui/material/Box';
import IconButton from '@mui/material/IconButton';
import MuiLink from '@mui/material/Link';
import Tooltip from '@mui/material/Tooltip';
import Typography from '@mui/material/Typography';
import React from 'react';
import { PLUGIN_NAME } from './store';

/** A link that leaves Headlamp for KubeiQ, in a new tab that cannot reach back. */
export function OpenInKubeiq(props: { href: string; label?: string }) {
  return (
    <MuiLink href={props.href} target="_blank" rel="noopener noreferrer" underline="hover">
      {props.label ?? 'Open in KubeiQ'}
      <Box component="span" sx={{ ml: 0.5, verticalAlign: 'middle', display: 'inline-flex' }}>
        <Icon icon="mdi:open-in-new" width="14" aria-hidden />
      </Box>
    </MuiLink>
  );
}

export function SettingsLink(props: { children: React.ReactNode }) {
  return (
    <HeadlampLink routeName="pluginDetails" params={{ name: PLUGIN_NAME }}>
      {props.children}
    </HeadlampLink>
  );
}

export function SeverityLabel(props: { severity: string }) {
  const critical = props.severity === 'critical' || props.severity === 'failing';
  return (
    <StatusLabel status={critical ? 'error' : 'warning'}>
      {critical ? 'Failing' : 'Degraded'}
    </StatusLabel>
  );
}

/** A fix command: text to read and copy. The plugin never runs it. */
export function Command(props: { text: string }) {
  const [copied, setCopied] = React.useState(false);
  const timer = React.useRef<ReturnType<typeof setTimeout>>();
  React.useEffect(() => () => clearTimeout(timer.current), []);

  function copy() {
    navigator.clipboard?.writeText(props.text).then(
      () => {
        setCopied(true);
        clearTimeout(timer.current);
        timer.current = setTimeout(() => setCopied(false), 2000);
      },
      () => setCopied(false)
    );
  }

  return (
    <Box
      sx={{
        display: 'flex',
        alignItems: 'flex-start',
        gap: 1,
        bgcolor: 'action.hover',
        borderRadius: 1,
        px: 1.5,
        py: 1,
      }}
    >
      <Box
        component="pre"
        sx={{
          m: 0,
          flex: 1,
          minWidth: 0,
          fontFamily: 'monospace',
          fontSize: '0.85rem',
          whiteSpace: 'pre-wrap',
          overflowWrap: 'anywhere',
        }}
      >
        {props.text}
      </Box>
      <Tooltip title={copied ? 'Copied' : 'Copy'}>
        <IconButton size="small" onClick={copy} aria-label="Copy the command">
          <Icon icon={copied ? 'mdi:check' : 'mdi:content-copy'} width="18" />
        </IconButton>
      </Tooltip>
    </Box>
  );
}

export function Quiet(props: { children: React.ReactNode }) {
  return (
    <Typography variant="body2" color="text.secondary" sx={{ py: 1 }}>
      {props.children}
    </Typography>
  );
}

/** The sentence for a cluster KubeiQ could not be matched to. */
export function Unmatched(props: { cluster: string; how: 'none' | 'ambiguous' }) {
  return (
    <Quiet>
      {props.how === 'ambiguous'
        ? `More than one cluster in KubeiQ is named like "${props.cluster}". `
        : `KubeiQ has no cluster named "${props.cluster}" that your token can read. `}
      <SettingsLink>Choose the cluster in the plugin's settings</SettingsLink>.
    </Quiet>
  );
}
