/** @vitest-environment happy-dom */
import { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { NodeDetail } from '../src/features/nodes/NodeDetail';
import { NodeList } from '../src/features/nodes/NodeList';
import { RunDetail } from '../src/features/runs/RunDetail';
import { RunWaitNotice } from '../src/features/runs/RunWaitNotice';
import type { RunWaiting } from '../src/contracts/types';
import * as client from '../src/shared/api/client';
import { observedNode } from '../src/shared/api/nodeObservation';

const NOW = '2026-12-31T00:00:00Z';
const node = observedNode({ nodeId: 'node-1', status: 'online', lastHeartbeatAt: NOW }, NOW);
const waiting: RunWaiting = {
  reason: 'node_slots_full', nodeId: 'node-1', slots: { nodeId: 'node-1', limit: 2, usedByProject: 2 },
  startNotAfter: '2026-12-31T00:01:00Z', observedAt: NOW,
};
const refusal = (status: number) => new client.ApiError({
  type: 'about:blank', title: 'refused', status, detail: '', code: 'AUTH-0030', category: 'AUTH', retryable: false,
  traceId: '0'.repeat(32),
} as never);

describe('why a scheduled Run waits and how many slots its Node has', () => {
  let box: HTMLDivElement;
  let root: Root;
  beforeEach(() => {
    (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
    vi.useFakeTimers();
    box = document.body.appendChild(document.createElement('div'));
    root = createRoot(box);
  });
  afterEach(async () => {
    await act(async () => root.unmount());
    box.remove();
    vi.useRealTimers();
    vi.restoreAllMocks();
  });
  const wait = (ms: number) => act(async () => { await vi.advanceTimersByTimeAsync(ms); });
  const text = (id: string) => box.querySelector(`[data-testid="${id}"]`)?.textContent ?? null;

  it.each([
    ['not_submitted', '시작 접수가 아직 서버에 없습니다'],
    ['node_not_assigned', '이 노드의 상태를 볼 수 없습니다'],
    ['node_renewal', '정기 갱신 절차가 끝나지 않아'],
    ['start_deadline_passed', '시작 기한이 지났습니다'],
    ['node_long_run_unsupported', '긴 작업을 받도록 설정되어 있지 않습니다'],
    ['long_runs_closed', '새 긴 작업의 시작을 닫아 두었습니다'],
    ['node_slots_full', '동시 실행 자리를 모두 쓰고 있습니다'],
    ['node_busy', '지금 이 노드에 시작할 자리가 없습니다'],
    ['node_short_run_active', '먼저 보낸 짧은 실행이 아직 처리되고 있습니다'],
    ['no_recorded_blocker', '시작을 막는 사유는 없습니다'],
    ['something_new', '화면이 모르는 이유입니다 (something_new)'],
  ])('words the server reason %s', async (reason, words) => {
    await act(async () => root.render(
      <RunWaitNotice waiting={{ ...waiting, reason: reason as RunWaiting['reason'] }} testId="why" />));
    expect(text('why')).toContain(words);
    expect(text('why')).toContain('이 프로젝트가 쓰는 자리 2 / 노드 한도 2');
    expect(text('why')?.includes('시작 기한은')).toBe(reason !== 'start_deadline_passed');
  });

  it('says nothing about numbers or a deadline the server did not give, and nothing without a reason', async () => {
    await act(async () => root.render(
      <RunWaitNotice waiting={{ ...waiting, reason: 'not_submitted', slots: null, startNotAfter: null }} testId="why" />));
    expect(text('why')).not.toMatch(/자리|기한/);
    await act(async () => root.render(
      <RunWaitNotice waiting={{ ...waiting, reason: 'node_busy', slots: null }} testId="why" />));
    expect(text('why')).toContain('지금 이 노드에 시작할 자리가 없습니다.');
    expect(text('why')).not.toMatch(/한도|나머지|다른|프로젝트/);
    await act(async () => root.render(<RunWaitNotice testId="why" />));
    expect(text('why')).toBeNull();
  });

  it('shows the reason on the Run and removes it when the Run starts or can no longer be read', async () => {
    let result: unknown = {
      runId: 'run-1', projectId: 'p', state: 'scheduled', attemptCount: 0, stateUpdatedAt: NOW, commandId: 'c',
      nodeId: 'node-1', stopReceipt: null, evidence: null, output: null, waiting,
    };
    vi.spyOn(client, 'apiClient').mockImplementation(async (path: string) => {
      if (!path.endsWith('/result')) return {} as never;
      if (result instanceof Error) throw result;
      return result as never;
    });
    const run = { id: 'run-1', projectId: 'p', state: 'scheduled', version: 1, createdAt: NOW, updatedAt: NOW, stages: [] };
    await act(async () => root.render(<RunDetail run={run as never} onBack={() => undefined} />));
    await wait(0);
    expect(text('run-wait-reason')).toContain('동시 실행 자리를 모두 쓰고 있습니다');
    const read = result as object;
    result = new Error('network');
    await wait(2000);
    expect(text('run-wait-reason')).toBeNull();
    result = { ...read, state: 'running', waiting: undefined };
    await wait(30_000);
    expect(text('run-result-error')).toBeNull();
    expect(text('run-wait-reason')).toBeNull();
  });

  it('drops the reason as soon as the Run is running, before the next result arrives', async () => {
    const scheduled = {
      runId: 'run-1', projectId: 'p', state: 'scheduled', attemptCount: 0, stateUpdatedAt: NOW, commandId: 'c',
      nodeId: 'node-1', stopReceipt: null, evidence: null, output: null, waiting,
    };
    let reads = 0;
    let answer: (value: unknown) => void = () => undefined;
    vi.spyOn(client, 'apiClient').mockImplementation(async (path: string) => {
      if (!path.endsWith('/result')) return {} as never;
      reads += 1;
      return (reads === 1 ? scheduled : await new Promise((resolve) => { answer = resolve; })) as never;
    });
    const run = { id: 'run-1', projectId: 'p', state: 'scheduled', version: 1, createdAt: NOW, updatedAt: NOW, stages: [] };
    const show = (next: object) => act(async () => root.render(
      <RunDetail run={{ ...run, ...next } as never} onBack={() => undefined} />));
    await show({});
    await wait(0);
    expect(text('run-wait-reason')).toContain('동시 실행 자리를 모두 쓰고 있습니다');
    await show({ state: 'running', version: 2 });
    await wait(0);
    expect(reads).toBe(2);
    expect(text('run-wait-reason')).toBeNull();
    await act(async () => answer({ ...scheduled, state: 'running', waiting: undefined }));
    expect(text('run-wait-reason')).toBeNull();
  });

  it('shows used and allowed slots of each Node, and unknown once they are not current', async () => {
    let answer: unknown = { projectId: 'p', nodes: [{ nodeId: 'node-1', limit: 2, usedByProject: 1 }], observedAt: NOW };
    const read = vi.spyOn(client, 'apiClient').mockImplementation(async () => {
      if (answer instanceof Error) throw answer;
      return answer as never;
    });
    const other = { ...node, id: 'node-2' };
    await act(async () => root.render(<NodeList nodes={[node, other]} isLoading={false} error={null} projectId="p" />));
    await wait(0);
    expect(text('node-slots-node-1')).toContain('한도 2 · 이 프로젝트가 쓰는 자리 1');
    expect(text('node-slots-node-2')).toContain('미확인');
    answer = { projectId: 'p', nodes: [{ nodeId: 'node-1', limit: 2, usedByProject: 2 }], observedAt: NOW };
    await wait(5000);
    expect(text('node-slots-node-1')).toContain('한도 2 · 이 프로젝트가 쓰는 자리 2');
    answer = new Error('network');
    await wait(5000);
    expect(text('node-slots-node-1')).toBe('동시 실행 한도와 이 프로젝트가 쓰는 자리: 미확인');
    answer = refusal(403);
    await wait(5000);
    const calls = read.mock.calls.length;
    await wait(20_000);
    expect(read.mock.calls).toHaveLength(calls);
    expect(text('node-slots-node-1')).toBe('동시 실행 한도와 이 프로젝트가 쓰는 자리: 미확인');
  });

  it.each([
    { projectId: 'other', nodes: [{ nodeId: 'node-1', limit: 2, usedByProject: 1 }] },
    { projectId: 'p', nodes: [{ nodeId: 'node-1', limit: 0, usedByProject: 1 }] },
    { projectId: 'p', nodes: [{ nodeId: 'node-1', limit: 2 }] },
    {},
  ])('does not show an answer it cannot trust %#', async (answer) => {
    vi.spyOn(client, 'apiClient').mockResolvedValue(answer as never);
    await act(async () => root.render(<NodeDetail node={node} projectId="p" onBack={() => undefined} />));
    await wait(0);
    expect(text('node-detail-slots')).toBe('동시 실행 한도와 이 프로젝트가 쓰는 자리: 미확인');
  });
});
