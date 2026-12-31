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

// KubeiQ for Headlamp: KubeiQ's diagnosis and fix beside a failing workload.
//
// The plugin only reads, and only from KubeiQ's API: it adds no Kubernetes permissions and
// makes no request to a cluster.

import {
  DefaultDetailsViewSection,
  registerDetailsViewSectionsProcessor,
  registerPluginSettings,
  registerRoute,
  registerSidebarEntry,
} from '@kinvolk/headlamp-plugin/lib';
import IncidentsPage from './IncidentsPage';
import SettingsView from './SettingsView';
import { PLUGIN_NAME } from './store';
import WorkloadSection from './WorkloadSection';

const SECTION_ID = 'kubeiq-diagnosis';

registerDetailsViewSectionsProcessor(function addKubeiqSection(resource, sections) {
  // Namespaced objects only: KubeiQ files a problem under Kind/namespace/name.
  if (!resource?.jsonData?.metadata?.namespace) {
    return sections;
  }
  const has = (id: string) =>
    sections.findIndex(s => typeof s === 'object' && s !== null && 'id' in s && s.id === id);
  if (has(SECTION_ID) !== -1) {
    return sections; // the processor may run more than once
  }
  const section = {
    id: SECTION_ID,
    section: <WorkloadSection cluster={resource.cluster} object={resource.jsonData} />,
  };
  // Right under the header, where a failing workload's cause is seen first.
  const header = has(DefaultDetailsViewSection.MAIN_HEADER);
  const next = [...sections];
  next.splice(header === -1 ? next.length : header + 1, 0, section);
  return next;
});

registerSidebarEntry({
  parent: null,
  name: 'kubeiq',
  label: 'KubeiQ',
  url: '/kubeiq',
  icon: 'mdi:stethoscope',
});

registerRoute({
  path: '/kubeiq',
  sidebar: 'kubeiq',
  name: 'kubeiq',
  exact: true,
  component: IncidentsPage,
});

registerPluginSettings(PLUGIN_NAME, SettingsView, true);
