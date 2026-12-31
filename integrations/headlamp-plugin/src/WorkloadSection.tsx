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

// The "KubeiQ" section of a workload's details view.

import { NameValueTable, SectionBox } from '@kinvolk/headlamp-plugin/lib/CommonComponents';
import Box from '@mui/material/Box';
import {
  doctorUrl,
  isWorkload,
  ObjectLike,
  recurrenceText,
  timeAgo,
  workloadRefs,
} from './mapping';
import { Command, OpenInKubeiq, Quiet, SettingsLink, SeverityLabel, Unmatched } from './parts';
import { useDiagnosis } from './store';

export interface WorkloadSectionProps {
  /** Headlamp's name of the cluster the object is in. */
  cluster: string | null | undefined;
  /** The object as the Kubernetes API returned it. */
  object: ObjectLike;
}

function started(iso: string | null | undefined): string {
  const then = iso ? new Date(iso) : null;
  if (!then || Number.isNaN(then.getTime())) {
    return '';
  }
  return `${timeAgo(iso)} (${then.toLocaleString()})`;
}

export default function WorkloadSection({ cluster, object }: WorkloadSectionProps) {
  const refs = workloadRefs(object);
  const workload = isWorkload(object.kind);
  const result = useDiagnosis(cluster, object.metadata?.namespace, refs, workload);

  // A Service or an Ingress is mentioned only when KubeiQ has an incident for it: no section
  // on every ConfigMap saying that nothing is wrong, or that the plugin is not set up.
  const found = result.state === 'ready' && result.value.kind !== 'healthy';
  if (!workload && !found) {
    return null;
  }

  let body: JSX.Element;
  if (result.state === 'setup') {
    body = (
      <Quiet>
        <SettingsLink>Add KubeiQ's address and an API token</SettingsLink> to see its diagnosis
        here.
      </Quiet>
    );
  } else if (result.state === 'loading') {
    body = <Quiet>Checking…</Quiet>;
  } else if (result.state === 'unmatched') {
    body = <Unmatched cluster={cluster ?? ''} how={result.how} />;
  } else if (result.state === 'error') {
    body = <Quiet>{result.message}</Quiet>;
  } else if (result.value.kind === 'healthy') {
    body = <Quiet>No problem found.</Quiet>;
  } else {
    const { connection, clusterId, value } = result;
    const shown =
      value.kind === 'incident'
        ? {
            ref: value.incident.workload,
            severity: value.incident.severity,
            title: value.incident.title || value.incident.type,
            cause: value.incident.root_cause,
            command: value.incident.command,
            since: started(value.incident.first_seen),
            again: recurrenceText(value.incident.recurrence),
          }
        : {
            ref: value.workload.ref,
            severity: value.workload.status,
            title: value.workload.problem,
            cause: value.workload.reason,
            command: null,
            since: started(value.workload.since),
            again: '',
          };
    const link = doctorUrl(connection.address, clusterId, shown.ref);
    // A pod shows its Deployment's problem: say whose it is.
    const elsewhere = shown.ref !== refs[refs.length - 1];
    const rows = [
      {
        name: 'Problem',
        value: (
          <Box sx={{ display: 'flex', alignItems: 'center', gap: 1, flexWrap: 'wrap' }}>
            <SeverityLabel severity={shown.severity} />
            <span>{shown.title}</span>
          </Box>
        ),
      },
      {
        name: 'Workload',
        value: shown.ref,
        hide: !elsewhere,
      },
      {
        name: 'Root cause',
        value: <Box sx={{ whiteSpace: 'pre-wrap', overflowWrap: 'anywhere' }}>{shown.cause}</Box>,
        // Some problems have one sentence for both: say it once.
        hide: !shown.cause || shown.title.includes(shown.cause),
      },
      {
        name: 'Fix',
        value: shown.command ? (
          <Command text={shown.command} />
        ) : (
          <OpenInKubeiq href={link} label="See the fix in KubeiQ" />
        ),
      },
      {
        name: 'Started',
        value: (
          <>
            <Box>{shown.since}</Box>
            {shown.again && <Box sx={{ color: 'text.secondary' }}>{shown.again}</Box>}
          </>
        ),
        hide: !shown.since && !shown.again,
      },
      {
        name: 'Full diagnosis',
        value: <OpenInKubeiq href={link} />,
      },
    ];
    body = <NameValueTable rows={rows} />;
  }

  return <SectionBox title="KubeiQ">{body}</SectionBox>;
}
