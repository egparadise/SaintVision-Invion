// @vitest-environment happy-dom
import { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { ResourceExplorer } from '@/features/desktop/ResourceExplorer';
import { observedNode } from '@/shared/api/nodeObservation';

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const [WORKS, STALE, SILENT] = ['nod_works', 'nod_stale', 'nod_silent'];
// Exactly what the project Node list of the server carries: no metrics, no `schedulable`.
const nodes = [WORKS, STALE, SILENT].map((nodeId) => observedNode(
  { nodeId, status: 'online', lastHeartbeatAt: '2026-12-31T00:00:00Z', heartbeatAuthenticated: true },
  '2026-12-31T00:00:01Z'));
const amounts = { cpuMillicores: 0, ramBytes: 0, gpuDevices: 0 };
const judged = (nodeId: string, reason: string, status = reason === 'ready' ? 'active' : 'lost') => ({
  nodeId, hostname: nodeId, status, osType: 'linux', osVersion: 'unknown', agentVersion: '1',
  enrolledAt: '2026-12-30T00:00:00Z', heartbeatSequence: 0, labels: { availabilityReason: reason },
});
const capacity = (poolId: string, counted: string[], excludedNodes: Record<string, string> = {},
  memberCount = counted.length + Object.keys(excludedNodes).length) => ({
  poolId, name: poolId, memberCount, activeMemberCount: counted.length, excludedNodes,
  totalOffered: amounts, largestSingleNode: amounts, spareNow: amounts, unmeasuredNodes: [],
  nodes: counted.map((nodeId) => ({ nodeId, hostname: nodeId, offered: amounts, used: amounts, spare: amounts, measured: true })),
  units: {}, note: 'n',
});

let container: HTMLDivElement;
let root: Root;
let answer: (method: string, url: string) => unknown;
let sent: string[];

const reply = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), { status, headers: { 'content-type': 'application/json' } });
const byId = <T extends Element>(id: string) => container.querySelector<T>(`[data-testid="${id}"]`);
const options = () => Object.fromEntries(
  [...byId<HTMLSelectElement>('pool-member-select')!.options].map((o) => [o.value, { off: o.disabled, text: o.textContent }]));
const click = (id: string) => act(async () => { byId<HTMLButtonElement>(id)!.click(); });
const show = (list = nodes) => act(async () => { root.render(<ResourceExplorer nodes={list} initialTab="pools" />); });
const typePool = (text: string, wait = 450) => act(async () => {
  const input = byId<HTMLInputElement>('pool-id-input')!;
  Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')!.set!.call(input, text);
  input.dispatchEvent(new Event('input', { bubbles: true }));
  await new Promise((done) => setTimeout(done, wait));
});
const open = async (list = nodes) => { await show(list); await typePool('pool-default'); };

beforeEach(() => {
  container = document.body.appendChild(document.createElement('div'));
  root = createRoot(container);
  sent = [];
  answer = (_method, url) => url.startsWith('/v1/nodes?')
    ? { items: [judged(WORKS, 'ready'), judged(STALE, 'heartbeat-stale')], nextCursor: null }
    : capacity('pool-default', []);
  vi.stubGlobal('fetch', vi.fn(async (url: string, init?: RequestInit) => {
    const method = init?.method ?? 'GET';
    sent.push(`${method} ${url}`);
    const body = await answer(method, url);
    return body instanceof Response ? body : reply(body);
  }));
});
afterEach(async () => {
  await act(async () => root.unmount());
  container.remove();
  vi.unstubAllGlobals();
});

describe('choosing a pool member', () => {
  it('follows the server judgement, not the metrics the list leaves out', async () => {
    expect(nodes.every((n) => n.telemetryUnavailable && n.schedulable === undefined)).toBe(true);
    await open();
    const shown = options();
    expect(shown[WORKS]).toEqual({ off: false, text: `${WORKS} (${WORKS})` });
    expect(shown[STALE]!.off).toBe(true);
    expect(shown[STALE]!.text).toContain('최근 15초 안에 받은 상태 보고가 없음');
    expect(shown[SILENT]).toEqual({ off: true, text: expect.stringContaining('서버 판정을 확인하지 못함') });
  });

  it('chooses nothing when the judgement cannot be read, and sends nothing', async () => {
    answer = (_m, url) => url.startsWith('/v1/nodes?') ? reply({}, 503) : capacity('pool-default', []);
    await open();
    expect(Object.values(options()).every((o) => o.off)).toBe(true);
    await click('add-pool-member-btn');
    expect(byId('pool-action-error')?.textContent).toContain('서버 판정을 확인하지 못함');
    expect(sent.filter((line) => !line.startsWith('GET'))).toEqual([]);
  });

  it('treats a status and reason that disagree as no judgement, and reads every page', async () => {
    answer = (_m, url) => {
      if (!url.startsWith('/v1/nodes?')) return capacity('pool-default', []);
      return url.includes('cursor=')
        ? { items: [judged(WORKS, 'ready')], nextCursor: null }
        : { items: [judged(STALE, 'ready', 'lost')], nextCursor: STALE };
    };
    await open();
    expect(options()[WORKS]!.off).toBe(false);
    expect(options()[STALE]!.text).toContain('서버 판정을 확인하지 못함');
  });

  it('adds the shown Node when the list arrived after the screen opened', async () => {
    await open([]);
    await open();
    const members: string[] = [];
    const before = answer;
    answer = (method, url) => {
      if (method === 'PUT') { members.push(WORKS); return { poolId: 'pool-default', nodeId: WORKS, member: true }; }
      return url.endsWith('/capacity') ? capacity('pool-default', members) : before(method, url);
    };
    await click('add-pool-member-btn');
    expect(sent).toContain(`PUT /v1/pools/pool-default/members/${WORKS}`);
    expect(byId('pool-members')?.textContent).toContain(WORKS);
  });
});

describe('naming the pool first', () => {
  const pools = () => sent.filter((line) => line.includes('/v1/pools/'));

  it('asks nothing about a pool and only guides until an ID is typed', async () => {
    await show();
    expect(pools()).toEqual([]);
    expect(byId('pool-id-needed')?.textContent).toContain('ID를 입력하면');
    expect(byId('pool-capacity-error')).toBeNull();
    expect(byId('pool-members-notice')).toBeNull();
    expect(byId<HTMLButtonElement>('add-pool-member-btn')!.disabled).toBe(true);
    await typePool('   ');
    await click('pool-manual-refresh-btn');
    expect(pools()).toEqual([]);
  });

  it('reads the typed pool once, not each unfinished name', async () => {
    answer = (_m, url) => url.startsWith('/v1/nodes?') ? { items: [], nextCursor: null } : capacity('pol_1', []);
    await show();
    await typePool('po', 20);
    await typePool('pol_1');
    expect(pools()).toEqual(['GET /v1/pools/pol_1/capacity']);
    expect(byId('pool-id-needed')).toBeNull();
    expect(byId('pool-members-notice')?.textContent).toContain('구성원이 없습니다');
    await typePool('');
    expect(byId('pool-id-needed')).not.toBeNull();
    expect(pools()).toHaveLength(1);
  });

  it('still shows the refusal of the server for the typed pool', async () => {
    answer = (_m, url) => url.startsWith('/v1/nodes?') ? { items: [], nextCursor: null } : reply({}, 403);
    await show();
    await typePool('pol_1');
    expect(byId('pool-capacity-error')).not.toBeNull();
    await typePool('');
    expect(byId('pool-capacity-error')).toBeNull();
  });
});

describe('listing pool members', () => {
  it('shows existing members, counted or left out, and removes one', async () => {
    let excluded: Record<string, string> = { [STALE]: 'heartbeat-stale' };
    const before = answer;
    answer = (method, url) => {
      if (method === 'DELETE') { excluded = {}; return { poolId: 'pool-default', nodeId: STALE, removed: true }; }
      return url.endsWith('/capacity') ? capacity('pool-default', [WORKS], excluded) : before(method, url);
    };
    await open();
    expect(byId(`remove-pool-member-${WORKS}`)).not.toBeNull();
    expect(byId('pool-members')?.textContent).toContain('최근 15초 안에 받은 상태 보고가 없음');
    expect(byId('pool-members-notice')).toBeNull();
    await click(`remove-pool-member-${STALE}`);
    expect(sent).toContain(`DELETE /v1/pools/pool-default/members/${STALE}`);
    expect(byId(`remove-pool-member-${STALE}`)).toBeNull();
    expect(byId(`remove-pool-member-${WORKS}`)).not.toBeNull();
  });

  it.each([
    ['an empty pool', () => capacity('pool-default', []), '구성원이 없습니다'],
    ['a count that differs', () => capacity('pool-default', [WORKS], {}, 2), '모두 확인하지 못했습니다'],
    ['a refused read', () => reply({}, 403), '구성원을 확인하지 못했습니다'],
    ['an answer for another pool', () => capacity('pool-other', [WORKS]), '구성원을 확인하지 못했습니다'],
  ])('says what it knows for %s', async (_name, body, text) => {
    const before = answer;
    answer = (method, url) => url.endsWith('/capacity') ? body() : before(method, url);
    await open();
    expect(byId('pool-members-notice')?.textContent).toContain(text);
  });
});

describe('what a measured pool Node really measured', () => {
  const GiB = 1024 ** 3;
  const cells = () => [...container.querySelectorAll('[data-testid="pool-node-breakdown-table"] tbody td')].map((td) => td.textContent);
  const table = async (row: object, list = nodes, judgedNodes = [judged(WORKS, 'ready')]) => {
    answer = (_method, url) => url.startsWith('/v1/nodes?')
      ? { items: judgedNodes, nextCursor: null }
      : { ...capacity('pool-default', [WORKS]), nodes: [{ nodeId: WORKS, hostname: 'works', measured: true, ...row }] };
    await open(list);
    return cells();
  };
  // The integrated server fills CPU and RAM only and leaves the GPU at 0.
  const cpuAndRam = {
    offered: { cpuMillicores: 8000, ramBytes: 16 * GiB, gpuDevices: 0 },
    used: { cpuMillicores: 3000, ramBytes: 4 * GiB, gpuDevices: 0 },
    spare: { cpuMillicores: 5000, ramBytes: 12 * GiB, gpuDevices: 0 },
  };
  const sampled = (used: number) => ({
    offered: { ...cpuAndRam.offered, gpuDevices: 2 },
    used: { ...cpuAndRam.used, gpuDevices: used },
    spare: { ...cpuAndRam.spare, gpuDevices: 2 - used },
  });
  const unjudged = nodes.map((n) => ({ ...n, heartbeatAuthenticated: false }));

  it.each([
    ['the Node list', nodes, []],
    ['the server judgement', unjudged, [judged(WORKS, 'ready')]],
  ])('claims only CPU and RAM, reservations included, when %s shows a heartbeat server', async (_name, list, judgedNodes) => {
    const [, offered, used, spare, label] = await table(cpuAndRam, list, judgedNodes);
    // Nothing offered is a known 0; how much is used is not known.
    expect(offered).toMatch(/ · 0 GPU$/);
    expect(spare).toMatch(/ · 0 GPU$/);
    expect(used).toMatch(/^3C · 4(\.0+)? Gi?B \(CPU·RAM은 예약한 양 포함\) · GPU 사용량은 측정하지 않음$/);
    expect(used).not.toContain('0 GPU');
    expect(label).toBe('CPU·RAM만 실측 (CPU and RAM measured)');
  });

  it.each([1, 0])('keeps the GPU figure of a server that samples it (%i used)', async (gpus) => {
    const [, offered, used, , label] = await table(sampled(gpus), unjudged, []);
    expect(offered).toMatch(/ · 2 GPU$/);
    expect(used).toMatch(new RegExp(` · ${gpus} GPU$`));
    // Its amounts are usage samples alone.
    expect(used).not.toContain('예약');
    expect(label).toBe('실측 (measured)');
  });

  it('does not call a GPU measured that such a server gives no amount for', async () => {
    const [, , used, , label] = await table(cpuAndRam, unjudged, []);
    expect(used).toMatch(/ · GPU 사용량 측정값 없음$/);
    expect(used).not.toContain('예약');
    expect(label).toBe('CPU·RAM만 실측 (CPU and RAM measured)');
  });
});
