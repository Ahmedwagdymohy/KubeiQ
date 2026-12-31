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

// The "KubeiQ" page of a cluster: every incident KubeiQ has open there.

import { K8s } from '@kinvolk/headlamp-plugin/lib';
import { SectionBox, SimpleTable } from '@kinvolk/headlamp-plugin/lib/CommonComponents';
import Box from '@mui/material/Box';
import type { Incident } from './api';
import { doctorUrl, recurrenceText, timeAgo } from './mapping';
import { OpenInKubeiq, Quiet, SettingsLink, SeverityLabel, Unmatched } from './parts';
import { useOpenIncidents } from './store';

export default function IncidentsPage() {
  const cluster = K8s.useCluster();
  const result = useOpenIncidents(cluster);

  let body: JSX.Element;
  if (result.state === 'setup') {
    body = (
      <Quiet>
        <SettingsLink>Add KubeiQ's address and an API token</SettingsLink> to see this cluster's
        incidents.
      </Quiet>
    );
  } else if (result.state === 'loading') {
    body = <Quiet>Checking…</Quiet>;
  } else if (result.state === 'unmatched') {
    body = <Unmatched cluster={cluster ?? ''} how={result.how} />;
  } else if (result.state === 'error') {
    body = <Quiet>{result.message}</Quiet>;
  } else {
    const { connection, clusterId, value } = result;
    body = (
      <>
        <SimpleTable
          emptyMessage="No open incidents."
          data={value}
          columns={[
            {
              label: 'Status',
              gridTemplate: 'min-content',
              getter: (i: Incident) => <SeverityLabel severity={i.severity} />,
            },
            { label: 'Workload', gridTemplate: 1, getter: (i: Incident) => i.workload },
            {
              label: 'Problem',
              gridTemplate: 2,
              getter: (i: Incident) => {
                const title = i.title || i.type;
                // Some problems have one sentence for both: say it once.
                const cause = title.includes(i.root_cause) ? '' : i.root_cause;
                return (
                  <Box sx={{ whiteSpace: 'normal', overflowWrap: 'anywhere' }}>
                    <Box sx={{ fontWeight: 600 }}>{title}</Box>
                    {cause && <Box sx={{ color: 'text.secondary' }}>{cause}</Box>}
                  </Box>
                );
              },
            },
            {
              label: 'Started',
              gridTemplate: 'max-content',
              getter: (i: Incident) => (
                <>
                  <Box>{timeAgo(i.first_seen)}</Box>
                  <Box sx={{ color: 'text.secondary' }}>{recurrenceText(i.recurrence)}</Box>
                </>
              ),
            },
            {
              label: '',
              gridTemplate: 'max-content',
              getter: (i: Incident) => (
                <OpenInKubeiq href={doctorUrl(connection.address, clusterId, i.workload)} />
              ),
            },
          ]}
        />
        <Box sx={{ pt: 2 }}>
          <OpenInKubeiq
            href={doctorUrl(connection.address, clusterId)}
            label="Open this cluster in KubeiQ"
          />
        </Box>
      </>
    );
  }

  return <SectionBox title="KubeiQ incidents">{body}</SectionBox>;
}
