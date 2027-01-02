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

import '@testing-library/jest-dom';
import { render, screen } from '@testing-library/react';
import type { Diagnosis, Loaded } from './store';
import WorkloadSection from './WorkloadSection';

let result: Loaded<Diagnosis>;

vi.mock('./store', () => ({
  PLUGIN_NAME: 'kubeiq',
  useDiagnosis: () => result,
}));

// Headlamp's components need its theme, router and store. Plain elements keep the test about
// this plugin: what it shows, and that it shows it as text.
vi.mock('@kinvolk/headlamp-plugin/lib/CommonComponents', () => ({
  SectionBox: (props: { title: string; children: React.ReactNode }) => (
    <section>
      <h2>{props.title}</h2>
      {props.children}
    </section>
  ),
  NameValueTable: (props: {
    rows: { name: string; value?: React.ReactNode; hide?: boolean }[];
  }) => (
    <dl>
      {props.rows
        .filter(row => !row.hide)
        .map(row => (
          <div key={row.name}>
            <dt>{row.name}</dt>
            <dd>{row.value}</dd>
          </div>
        ))}
    </dl>
  ),
  StatusLabel: (props: { children: React.ReactNode }) => <span>{props.children}</span>,
  Link: (props: { children: React.ReactNode }) => <a href="#settings">{props.children}</a>,
}));

const connection = { address: 'https://kubeiq.example.com', token: 'kiqpat_' + 'a'.repeat(43) };
const deployment = { kind: 'Deployment', metadata: { name: 'payment', namespace: 'shop' } };
const pod = {
  kind: 'Pod',
  metadata: {
    name: 'payment-7d9f8c6b5-x2k4q',
    namespace: 'shop',
    labels: { 'pod-template-hash': '7d9f8c6b5' },
    ownerReferences: [{ kind: 'ReplicaSet', name: 'payment-7d9f8c6b5', controller: true }],
  },
};

function incident(over: Record<string, unknown> = {}): Loaded<Diagnosis> {
  return {
    state: 'ready',
    connection,
    clusterId: 'gke:prod',
    value: {
      kind: 'incident',
      incident: {
        id: '1',
        cluster_id: 'gke:prod',
        namespace: 'shop',
        workload: 'Deployment/shop/payment',
        type: 'CrashLoopBackOff',
        severity: 'critical',
        title: 'payment: CrashLoopBackOff',
        root_cause: 'Environment variable DATABASE_URL is missing',
        command: 'kubectl set env deployment/payment DATABASE_URL=<database-url> -n shop',
        status: 'open',
        first_seen: '2026-12-31T09:00:00Z',
        last_seen: '2026-12-31T09:05:00Z',
        recurrence: 3,
        ...over,
      },
    },
  };
}

describe('WorkloadSection', () => {
  it('shows the problem, the root cause, the fix as text and the link', () => {
    result = incident();
    render(<WorkloadSection cluster="prod" object={deployment} />);

    expect(screen.getByText('Failing')).toBeInTheDocument();
    expect(screen.getByText('payment: CrashLoopBackOff')).toBeInTheDocument();
    expect(screen.getByText('Environment variable DATABASE_URL is missing')).toBeInTheDocument();
    expect(
      screen.getByText('kubectl set env deployment/payment DATABASE_URL=<database-url> -n shop')
    ).toBeInTheDocument();
    expect(screen.getByText(/Third time in 7 days/)).toBeInTheDocument();

    const link = screen.getByRole('link', { name: /Open in KubeiQ/ });
    const url = new URL(link.getAttribute('href') as string);
    expect(url.origin).toBe('https://kubeiq.example.com');
    expect(url.searchParams.get('cluster')).toBe('gke:prod');
    expect(url.searchParams.get('focus')).toBe('Deployment/shop/payment');
    expect(link).toHaveAttribute('rel', 'noopener noreferrer');
    // A deployment's own problem does not repeat the workload's name.
    expect(screen.queryByText('Workload')).not.toBeInTheDocument();
  });

  it('offers to copy the command and nothing that would run it', () => {
    result = incident();
    render(<WorkloadSection cluster="prod" object={deployment} />);
    const buttons = screen.getAllByRole('button').map(b => b.getAttribute('aria-label'));
    expect(buttons).toEqual(['Copy the command']);
  });

  it('renders what KubeiQ sends as text, never as HTML', () => {
    result = incident({
      title: '<img src=x onerror=alert(1)>',
      root_cause: '<script>alert(1)</script><b>bold</b>',
      command: '<a href="javascript:alert(1)">run</a>',
    });
    const { container } = render(<WorkloadSection cluster="prod" object={deployment} />);
    expect(screen.getByText('<script>alert(1)</script><b>bold</b>')).toBeInTheDocument();
    expect(container.querySelector('img, script, b')).toBeNull();
    expect(container.querySelector('a[href^="javascript"]')).toBeNull();
  });

  it("says whose problem it is on a pod's page", () => {
    result = incident();
    render(<WorkloadSection cluster="prod" object={pod} />);
    expect(screen.getByText('Workload')).toBeInTheDocument();
    expect(screen.getByText('Deployment/shop/payment')).toBeInTheDocument();
  });

  it('links to KubeiQ for the fix when Watch has not recorded the problem yet', () => {
    result = {
      state: 'ready',
      connection,
      clusterId: 'gke:prod',
      value: {
        kind: 'unhealthy',
        workload: {
          ref: 'Deployment/shop/payment',
          kind: 'Deployment',
          namespace: 'shop',
          name: 'payment',
          status: 'degraded',
          problem: 'ReadinessProbeFailing',
          reason: 'The probe targets port 8081',
          since: null,
        },
      },
    };
    render(<WorkloadSection cluster="prod" object={deployment} />);
    expect(screen.getByText('Degraded')).toBeInTheDocument();
    expect(screen.getByText('The probe targets port 8081')).toBeInTheDocument();
    expect(screen.getByRole('link', { name: /See the fix in KubeiQ/ })).toBeInTheDocument();
    expect(screen.queryByText('Started')).not.toBeInTheDocument();
    expect(screen.queryByRole('button')).not.toBeInTheDocument();
  });

  it('is one quiet line for a healthy workload', () => {
    result = { state: 'ready', connection, clusterId: 'gke:prod', value: { kind: 'healthy' } };
    render(<WorkloadSection cluster="prod" object={deployment} />);
    expect(screen.getByText('No problem found.')).toBeInTheDocument();
    expect(screen.queryByRole('link')).not.toBeInTheDocument();
  });

  it('shows a Service only while KubeiQ has an incident for it', () => {
    const service = { kind: 'Service', metadata: { name: 'checkout', namespace: 'shop' } };
    for (const quiet of [
      { state: 'setup' },
      { state: 'loading' },
      { state: 'error', message: 'x' },
      { state: 'ready', connection, clusterId: 'gke:prod', value: { kind: 'healthy' } },
    ] as Loaded<Diagnosis>[]) {
      result = quiet;
      const { container, unmount } = render(<WorkloadSection cluster="prod" object={service} />);
      expect(container).toBeEmptyDOMElement();
      unmount();
    }

    result = incident({ workload: 'Service/shop/checkout', title: 'checkout: SelectorMismatch' });
    render(<WorkloadSection cluster="prod" object={service} />);
    expect(screen.getByText('checkout: SelectorMismatch')).toBeInTheDocument();
  });

  it('says a sentence once when the title already holds the root cause', () => {
    result = incident({ title: 'payment: keeps crashing', root_cause: 'keeps crashing' });
    render(<WorkloadSection cluster="prod" object={deployment} />);
    expect(screen.queryByText('Root cause')).not.toBeInTheDocument();
  });

  it('says what to do before it is set up, when unmatched, and on an error', () => {
    result = { state: 'setup' };
    const first = render(<WorkloadSection cluster="prod" object={deployment} />);
    expect(screen.getByText(/Add KubeiQ's address and an API token/)).toBeInTheDocument();
    first.unmount();

    result = { state: 'unmatched', how: 'none' };
    const second = render(<WorkloadSection cluster="prod" object={deployment} />);
    expect(screen.getByText(/KubeiQ has no cluster named "prod"/)).toBeInTheDocument();
    second.unmount();

    result = { state: 'error', message: 'KubeiQ did not accept the API token.' };
    render(<WorkloadSection cluster="prod" object={deployment} />);
    expect(screen.getByText('KubeiQ did not accept the API token.')).toBeInTheDocument();
  });
});
