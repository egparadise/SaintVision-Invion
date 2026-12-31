// @vitest-environment happy-dom
// @ts-ignore
globalThis.IS_REACT_ACT_ENVIRONMENT = true;
import React, { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { IntranetDeploymentView } from '@/features/deployment/IntranetDeploymentView';
import { PlacementSimulator } from '@/features/placement/PlacementSimulator';

const GIB = 1024 ** 3;
const amount = (cpuMillicores: number, ramBytes: number) => ({ cpuMillicores, ramBytes, gpuDevices: 0 });
const capacity = (poolId: string, spare: object, total: object, active = 1) => ({
  poolId, name: poolId, memberCount: 2, activeMemberCount: active, totalOffered: total, spareNow: spare,
  largestSingleNode: total, nodes: [], note: '', units: {}, unmeasuredNodes: [],
});
const release = (releaseId: string, version: string) => ({
  releaseId, version, componentCount: 1, manifestSha256: 'a'.repeat(64), createdAt: '2026-12-31T00:00:00Z',
  components: [{ name: `part-of-${version}`, kind: 'service', digest: 'b'.repeat(64) }],
  operatorSignOff: false, operatorSignOffBlockedBy: 'release-acceptance-prerequisites-unavailable',
  requiredDistinctOperatorCount: 2, confirmedOperatorCount: 0, matchingAcceptedUserCount: 0, acceptanceCount: 0,
});

let host: HTMLDivElement;
let root: Root;
let asked: string[];
/** Answers by path; a held path answers when the test lets it. */
let routes: Record<string, unknown>;
let held: Map<string, () => void>;
const hold = (path: string) => { held.set(path, () => undefined); };
const answer = (path: string) => act(async () => { held.get(path)!(); await Promise.resolve(); });

beforeEach(() => {
  host = document.createElement('div');
  document.body.appendChild(host);
  root = createRoot(host);
  asked = [];
  held = new Map();
  vi.spyOn(globalThis, 'fetch').mockImplementation(async (input: any) => {
    const path = String(input).split('?')[0];
    asked.push(path);
    if (held.has(path)) await new Promise<void>((done) => held.set(path, done));
    const body = routes[path];
    return new Response(JSON.stringify(body ?? { title: 'x', status: 404, code: 'RES-0004', detail: 'none' }), {
      status: body ? 200 : 404, headers: { 'Content-Type': body ? 'application/json' : 'application/problem+json' },
    });
  });
});
afterEach(() => { act(() => root.unmount()); host.remove(); vi.restoreAllMocks(); });

const show = async (element: React.ReactElement) => { await act(async () => { root.render(element); }); };
const at = <T extends HTMLElement>(id: string) => host.querySelector(`[data-testid="${id}"]`) as T | null;
const press = (name: string) => act(async () => {
  [...host.querySelectorAll('button')].find((button) => button.textContent!.includes(name))!.click();
});

describe('the pool list on the placement tab', () => {
  beforeEach(() => {
    routes = {
      '/v1/pools': { count: 2, items: [
        { poolId: 'pol_1', projectId: 'prj_1', name: 'first', status: 'active', memberCount: 2 },
        { poolId: 'pol_2', projectId: 'prj_1', name: 'second', status: 'active', memberCount: 1 },
      ] },
      '/v1/pools/pol_1/capacity': capacity('pol_1', amount(3000, 4 * GIB), amount(8000, 16 * GIB)),
      '/v1/pools/pol_2/capacity': capacity('pol_2', amount(5000, 6 * GIB), amount(6000, 10 * GIB)),
    };
  });

  it('shows every pool the server lists and the capacity of the chosen one', async () => {
    await show(<PlacementSimulator nodes={[]} />);
    expect(asked).toContain('/v1/pools');
    expect(host.textContent).toContain('first (2 노드)');
    expect(host.textContent).toContain('second (1 노드)');
    expect(host.textContent).toContain('3 / 8 Cores');
    await press('second');
    expect(host.textContent).toContain('5 / 6 Cores');
    expect(host.textContent).not.toContain('3 / 8 Cores');
  });

  it('does not show the numbers of the pool chosen before while the new ones are read', async () => {
    await show(<PlacementSimulator nodes={[]} />);
    hold('/v1/pools/pol_2/capacity');
    await press('second');
    expect(at('pool-capacity-loading')).not.toBeNull();
    expect(host.textContent).not.toContain('3 / 8 Cores');
  });

  it('does not let a late answer for the first pool replace the second', async () => {
    hold('/v1/pools/pol_1/capacity');
    await show(<PlacementSimulator nodes={[]} />);
    await press('second');
    expect(host.textContent).toContain('5 / 6 Cores');
    await answer('/v1/pools/pol_1/capacity');
    expect(host.textContent).toContain('5 / 6 Cores');
    expect(host.textContent).not.toContain('3 / 8 Cores');
  });

  it('does not round what is left up to more than there is', async () => {
    routes['/v1/pools/pol_1/capacity'] = capacity('pol_1', amount(500, 0.5 * GIB), amount(1500, 1.5 * GIB));
    await show(<PlacementSimulator nodes={[]} />);
    expect(host.textContent).toContain('0.5 / 1.5 Cores');
    expect(host.textContent).toContain('0.5 / 1.5 GB');
    routes['/v1/pools/pol_2/capacity'] = capacity('pol_2', amount(1999, 2 * GIB - 1), amount(2000, 2 * GIB));
    await press('second');
    expect(host.textContent).toContain('1.99 / 2 Cores');
    expect(host.textContent).toContain('1.99 / 2 GB');
  });

  it('does not let a late failure for the first pool cover the second', async () => {
    delete routes['/v1/pools/pol_1/capacity'];
    hold('/v1/pools/pol_1/capacity');
    await show(<PlacementSimulator nodes={[]} />);
    await press('second');
    await answer('/v1/pools/pol_1/capacity');
    expect(at('pool-capacity-error')).toBeNull();
    expect(host.textContent).toContain('5 / 6 Cores');
  });

  it('keeps the preview of the pool that is chosen', async () => {
    const preview = (poolId: string, candidateCount: number) => ({ poolId, candidates: [], candidateCount, units: {} });
    routes['/v1/pools/pol_1/placement-preview'] = preview('pol_1', 7);
    routes['/v1/pools/pol_2/placement-preview'] = preview('pol_2', 3);
    await show(<PlacementSimulator nodes={[]} />);
    expect(host.textContent).toContain('적격 노드 7대 확인 (풀: pol_1)');
    hold('/v1/pools/pol_2/placement-preview');
    await press('second');
    expect(host.textContent).not.toContain('적격 노드 7대');
    await answer('/v1/pools/pol_2/placement-preview');
    held.clear();
    hold('/v1/pools/pol_1/placement-preview');
    await press('first');
    await press('second');
    await answer('/v1/pools/pol_1/placement-preview');
    expect(host.textContent).toContain('적격 노드 3대 확인 (풀: pol_2)');
  });
});

describe('the release list on the deployment tab', () => {
  const view = () => <IntranetDeploymentView currentUser={{ id: 'u', name: 'U', role: 'operator' }} />;
  beforeEach(() => {
    const [one, two, three] = [release('rel_1', '1.0'), release('rel_2', '2.0'), release('rel_3', '3.0')];
    routes = {
      '/v1/release-manifests': { items: [one, two, three], nextCursor: null },
      '/v1/release-manifests/rel_1': { release: one, acceptances: [] },
      '/v1/release-manifests/rel_2': { release: two, acceptances: [] },
      '/v1/release-manifests/rel_3': { release: three, acceptances: [] },
    };
  });
  const choose = (id: string) => act(async () => {
    const select = at<HTMLSelectElement>('deployment-release-selector')!;
    select.value = id;
    select.dispatchEvent(new Event('change', { bubbles: true }));
  });

  it('lists every release and shows the parts of the chosen one', async () => {
    await show(view());
    expect(at<HTMLSelectElement>('deployment-release-selector')!.options.length).toBe(3);
    expect(at('server-release-version')!.textContent).toBe('1.0');
    await choose('rel_2');
    expect(at('server-release-version')!.textContent).toBe('2.0');
    expect(at('server-components-list')!.textContent).toContain('part-of-2.0');
  });

  it('keeps the release that is chosen when an earlier answer arrives late', async () => {
    await show(view());
    hold('/v1/release-manifests/rel_2');
    await choose('rel_2');
    await choose('rel_3');
    await answer('/v1/release-manifests/rel_2');
    expect(at<HTMLSelectElement>('deployment-release-selector')!.value).toBe('rel_3');
    expect(at('server-release-version')!.textContent).toBe('3.0');
  });

  it('clears the earlier release at once and drops its late failure', async () => {
    delete routes['/v1/release-manifests/rel_2'];
    await show(view());
    hold('/v1/release-manifests/rel_2');
    await choose('rel_2');
    expect(at('server-release-version')).toBeNull();
    await choose('rel_3');
    await answer('/v1/release-manifests/rel_2');
    expect(host.querySelector('[role="alert"]')).toBeNull();
    expect(at('server-release-version')!.textContent).toBe('3.0');
  });

  it('still says why when the chosen release cannot be read', async () => {
    delete routes['/v1/release-manifests/rel_2'];
    await show(view());
    await choose('rel_2');
    expect(host.querySelector('[role="alert"]')!.textContent).toContain('404 Not Found');
    expect(at('server-release-version')).toBeNull();
  });
});
