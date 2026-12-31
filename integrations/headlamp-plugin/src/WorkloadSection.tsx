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
import { doctorUrl, ObjectLike, recurrenceText, timeAgo, workloadRefs } from './mapping';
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
  const result = useDiagnosis(cluster, object.metadata?.namespace, refs);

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
    const found =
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
    const link = doctorUrl(connection.address, clusterId, found.ref);
    // A pod shows its Deployment's problem: say whose it is.
    const elsewhere = found.ref !== refs[refs.length - 1];
    const rows = [
      {
        name: 'Problem',
        value: (
          <Box sx={{ display: 'flex', alignItems: 'center', gap: 1, flexWrap: 'wrap' }}>
            <SeverityLabel severity={found.severity} />
            <span>{found.title}</span>
          </Box>
        ),
      },
      {
        name: 'Workload',
        value: found.ref,
        hide: !elsewhere,
      },
      {
        name: 'Root cause',
        value: <Box sx={{ whiteSpace: 'pre-wrap', overflowWrap: 'anywhere' }}>{found.cause}</Box>,
        hide: !found.cause,
      },
      {
        name: 'Fix',
        value: found.command ? (
          <Command text={found.command} />
        ) : (
          <OpenInKubeiq href={link} label="See the fix in KubeiQ" />
        ),
      },
      {
        name: 'Started',
        value: [found.since, found.again].filter(Boolean).join(' · '),
        hide: !found.since && !found.again,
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
