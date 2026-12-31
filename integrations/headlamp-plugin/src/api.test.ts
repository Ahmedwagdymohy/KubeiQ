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

import {
  Connection,
  connectionOf,
  forget,
  get,
  isPlainHttp,
  KubeiqError,
  listClusters,
  looksLikeToken,
  namespaceHealth,
  normalizeAddress,
  openIncidents,
} from './api';

const TOKEN = 'kiqpat_' + 'a'.repeat(43);
const connection: Connection = { address: 'https://kubeiq.example.com', token: TOKEN };

function answer(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  });
}

beforeEach(() => forget());

describe('normalizeAddress', () => {
  it('keeps the origin only', () => {
    expect(normalizeAddress(' https://kubeiq.example.com/doctor?id=1 ')).toBe(
      'https://kubeiq.example.com'
    );
    expect(normalizeAddress('http://localhost:3000/')).toBe('http://localhost:3000');
  });

  it('refuses what is not a web address', () => {
    for (const bad of ['', '  ', 'kubeiq.example.com', 'javascript:alert(1)', 'file:///etc']) {
      expect(normalizeAddress(bad)).toBeNull();
    }
  });

  it('refuses credentials in the address', () => {
    expect(normalizeAddress('https://admin:secret@kubeiq.example.com')).toBeNull();
  });
});

describe('isPlainHttp', () => {
  it('warns for http to another machine only', () => {
    expect(isPlainHttp('http://kubeiq.internal')).toBe(true);
    expect(isPlainHttp('http://localhost:3000')).toBe(false);
    expect(isPlainHttp('http://127.0.0.1:3000')).toBe(false);
    expect(isPlainHttp('https://kubeiq.internal')).toBe(false);
  });
});

describe('connectionOf', () => {
  it('needs an address and a personal token', () => {
    expect(connectionOf('https://kubeiq.example.com/', ` ${TOKEN} `)).toEqual(connection);
    expect(connectionOf('', TOKEN)).toBeNull();
    expect(connectionOf('https://kubeiq.example.com', '')).toBeNull();
  });

  it('never accepts something that is not a personal token, such as the master key', () => {
    expect(looksLikeToken('3f9c1d0e7ab24c5d9e8f7a6b5c4d3e2f')).toBe(false);
    expect(looksLikeToken('kiqpat_short')).toBe(false);
    expect(connectionOf('https://kubeiq.example.com', 'sk-master-key-value-0123456789')).toBeNull();
  });
});

describe('get', () => {
  it('sends a GET with the token, no cookies, and refuses redirects', async () => {
    const fetcher = vi.fn().mockResolvedValue(answer([{ id: 'a' }]));
    await get(
      connection,
      '/incidents',
      { status: 'open', cluster_id: 'kind kq', skip: undefined },
      fetcher
    );

    const [url, init] = fetcher.mock.calls[0];
    expect(url).toBe('https://kubeiq.example.com/api/v1/incidents?status=open&cluster_id=kind+kq');
    expect(init.method).toBe('GET');
    expect(init.headers.Authorization).toBe(`Bearer ${TOKEN}`);
    expect(init.credentials).toBe('omit');
    expect(init.redirect).toBe('error');
    expect(init.body).toBeUndefined();
  });

  it("shows KubeiQ's own sentence for a refusal", async () => {
    const fetcher = vi
      .fn()
      .mockResolvedValue(answer({ detail: 'This API token does not work.' }, 401));
    await expect(get(connection, '/clusters', {}, fetcher)).rejects.toMatchObject({
      name: 'KubeiqError',
      status: 401,
      message: 'This API token does not work.',
    });
  });

  it('has a sentence when the refusal carries none', async () => {
    const fetcher = vi.fn().mockResolvedValue(new Response('<html>', { status: 403 }));
    await expect(get(connection, '/clusters', {}, fetcher)).rejects.toThrow(
      'Your KubeiQ user may not read this.'
    );
  });

  it('cuts a very long error short', async () => {
    const fetcher = vi.fn().mockResolvedValue(answer({ detail: 'x'.repeat(5000) }, 500));
    const error = await get<KubeiqError>(connection, '/clusters', {}, fetcher).catch(
      (e: KubeiqError) => e
    );
    expect(error.message.length).toBeLessThan(310);
  });

  it('points at the address and CORS when the browser blocks the request', async () => {
    const fetcher = vi.fn().mockRejectedValue(new TypeError('Failed to fetch'));
    const error = await get<KubeiqError>(connection, '/clusters', {}, fetcher).catch(
      (e: KubeiqError) => e
    );
    expect(error.message).toContain('https://kubeiq.example.com');
    expect(error.message).toContain('KUBEIQ_CORS_ORIGINS');
    expect(error.message).not.toContain(TOKEN);
  });

  it('says so when the answer is not JSON', async () => {
    const fetcher = vi.fn().mockResolvedValue(new Response('<html>hello</html>'));
    await expect(get(connection, '/clusters', {}, fetcher)).rejects.toThrow('cannot read');
  });
});

describe('cached reads', () => {
  it('asks once for the same thing', async () => {
    const fetcher = vi.fn().mockImplementation(async () => answer([]));
    await Promise.all([
      openIncidents(connection, 'c1', fetcher),
      openIncidents(connection, 'c1', fetcher),
    ]);
    await openIncidents(connection, 'c1', fetcher);
    expect(fetcher).toHaveBeenCalledTimes(1);

    await openIncidents(connection, 'c2', fetcher);
    expect(fetcher).toHaveBeenCalledTimes(2);
  });

  it('does not share answers between tokens or addresses', async () => {
    const fetcher = vi.fn().mockImplementation(async () => answer([]));
    await openIncidents(connection, 'c1', fetcher);
    await openIncidents({ ...connection, token: 'kiqpat_' + 'b'.repeat(43) }, 'c1', fetcher);
    await openIncidents({ ...connection, address: 'https://other.example.com' }, 'c1', fetcher);
    expect(fetcher).toHaveBeenCalledTimes(3);
  });

  it('asks again after a failure', async () => {
    const fetcher = vi
      .fn()
      .mockRejectedValueOnce(new TypeError('Failed to fetch'))
      .mockImplementation(async () => answer([]));
    await expect(openIncidents(connection, 'c1', fetcher)).rejects.toThrow();
    await expect(openIncidents(connection, 'c1', fetcher)).resolves.toEqual([]);
  });

  it('asks for open incidents of one cluster', async () => {
    const fetcher = vi.fn().mockImplementation(async () => answer([]));
    await openIncidents(connection, 'kind-kq-p2', fetcher);
    const url = new URL(fetcher.mock.calls[0][0]);
    expect(url.pathname).toBe('/api/v1/incidents');
    expect(url.searchParams.get('status')).toBe('open');
    expect(url.searchParams.get('cluster_id')).toBe('kind-kq-p2');
  });

  it('asks for the health of one namespace', async () => {
    const fetcher = vi
      .fn()
      .mockImplementation(async () => answer({ cluster_id: 'c1', unhealthy: [], checked_at: '' }));
    await namespaceHealth(connection, 'c1', 'shop', fetcher);
    const url = new URL(fetcher.mock.calls[0][0]);
    expect(url.pathname).toBe('/api/v1/fleet/health');
    expect(url.searchParams.get('namespace')).toBe('shop');
  });

  it('reads clusters with the name KubeiQ shows and the original one', async () => {
    const fetcher = vi
      .fn()
      .mockImplementation(async () =>
        answer([{ id: 'kubeconfig:prod', name: 'Production', context: 'gke_prod', server: 'x' }])
      );
    expect(await listClusters(connection, fetcher)).toEqual([
      { id: 'kubeconfig:prod', name: 'Production', context: 'gke_prod' },
    ]);
  });
});
