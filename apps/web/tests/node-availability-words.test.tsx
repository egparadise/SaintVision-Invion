// @vitest-environment happy-dom
// @ts-ignore
globalThis.IS_REACT_ACT_ENVIRONMENT = true;
import { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { ResourceExplorer } from '@/features/desktop/ResourceExplorer';
import { observedNode } from '@/shared/api/nodeObservation';
import * as clientModule from '@/shared/api/client';

const at = '2026-12-31T00:00:10Z';
const node = observedNode({
  nodeId: 'node_a', hostname: 'worker-a', status: 'online', osType: 'linux',
  lastHeartbeatAt: '2026-12-31T00:00:05Z', heartbeatAuthenticated: true,
}, at);
const detail = (status: string, labels: Record<string, string>) => ({
  node: {
    nodeId: 'node_a', hostname: 'worker-a', osType: 'linux', osVersion: 'unknown', agentVersion: '1',
    status, enrolledAt: at, lastHeartbeatAt: at, heartbeatSequence: 0, labels,
  },
  capabilities: [],
});

describe('words for a connected node that gets no work', () => {
  let box: HTMLDivElement;
  let root: Root;
  beforeEach(() => {
    vi.spyOn(clientModule, 'apiClient').mockRejectedValue(new Error('not used'));
    box = document.body.appendChild(document.createElement('div'));
    root = createRoot(box);
  });
  afterEach(async () => {
    await act(async () => root.unmount());
    box.remove();
    vi.restoreAllMocks();
  });
  const text = (id: string) => box.querySelector(`[data-testid="${id}"]`)?.textContent ?? null;
  const show = async (props: object, fetched = new Date()) => act(async () => root.render(
    <ResourceExplorer nodes={[node]} lastFetchedAt={fetched} {...props} />,
  ));

  it('says connected and gives the reason instead of a bare "lost"', async () => {
    await show({ initialTab: 'nodes', initialNodeDetail: detail('lost', { availabilityReason: 'confirmation-required' }) });
    expect(text('node-detail-connection')).toMatch(/^연결: 연결됨 · /);
    expect(text('node-detail-availability')).toBe('작업 배정: 지금은 안 됨 — 인증서가 바뀐 뒤 확인이 끝나지 않음');
    expect(box.textContent).not.toContain('하트비트 시퀀스');
  });

  it('does not claim a connection from an old list', async () => {
    await show({ initialTab: 'nodes', initialNodeDetail: detail('active', { availabilityReason: 'ready' }) },
      new Date(Date.now() - 60_000));
    expect(text('node-detail-connection')).toContain('지금 연결됐는지 확인할 수 없음');
    expect(text('node-detail-availability')).toBe('작업 배정: 가능');
  });

  it('keeps an unknown reason visible and a server without reasons labelled as registration', async () => {
    await show({ initialTab: 'nodes', initialNodeDetail: detail('lost', { availabilityReason: 'constructor' }) });
    expect(text('node-detail-availability')).toContain('알 수 없는 이유 (constructor)');
    await act(async () => root.unmount());
    root = createRoot(box);
    await show({ initialTab: 'nodes', initialNodeDetail: detail('enrolling', {}) });
    expect(text('node-detail-availability')).toBe('등록 상태: enrolling');
  });

  it('names the nodes left out of the pool capacity and why', async () => {
    const none = { cpuMillicores: 0, ramBytes: 0, gpuDevices: 0, vramBytes: 0, diskBytes: 0 };
    const capacity = {
      poolId: 'pool_a', memberCount: 1, activeMemberCount: 0, totalOffered: none, largestSingleNode: none,
      spareNow: none, unmeasuredNodes: [], nodes: [], excludedNodes: { node_a: 'heartbeat-stale' },
    };
    await show({ initialTab: 'pools', initialPoolCapacity: capacity, initialPoolCapacityState: 'success' });
    expect(text('pool-excluded-nodes-notice')).toContain('worker-a — 최근 15초 안에 받은 상태 보고가 없음');
  });
});
