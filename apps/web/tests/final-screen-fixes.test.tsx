// @vitest-environment happy-dom
// @ts-ignore
globalThis.IS_REACT_ACT_ENVIRONMENT = true;
import React, { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { ClusterOverview } from '@/features/dashboard/ClusterOverview';
import { GitReview } from '@/features/editor/GitReview';
import { ModelLineageView } from '@/features/mlops/ModelLineageView';
import { NodeDetail } from '@/features/nodes/NodeDetail';
import { NodeList } from '@/features/nodes/NodeList';
import { RunDetail } from '@/features/runs/RunDetail';
import { receiptOfResult, stopReasonText } from '@/features/runs/stopReceipt';
import { DeveloperStudio } from '@/features/studio/DeveloperStudio';
import * as client from '@/shared/api/client';
import { observedNode, shownNodeStatus } from '@/shared/api/nodeObservation';
import { setSessionOwner } from '@/shared/api/sessionOwner';

let host: HTMLDivElement;
let root: Root;
beforeEach(() => {
  sessionStorage.clear();
  host = document.createElement('div');
  document.body.appendChild(host);
  root = createRoot(host);
});
afterEach(() => { act(() => root.unmount()); host.remove(); setSessionOwner(null); vi.restoreAllMocks(); });
const show = (element: React.ReactElement) => act(async () => { root.render(element); });
const at = (id: string) => host.querySelector(`[data-testid="${id}"]`) as HTMLElement | null;
const set = (id: string, value: string) => act(async () => {
  const element = at(id) as HTMLInputElement | HTMLSelectElement;
  Object.getOwnPropertyDescriptor(Object.getPrototypeOf(element), 'value')!.set!.call(element, value);
  element.dispatchEvent(new Event(element.tagName === 'SELECT' ? 'change' : 'input', { bubbles: true }));
});
const click = (id: string) => act(async () => { at(id)!.click(); });

describe('Node badge and header use the same judgement', () => {
  const heard = '2026-12-31T00:00:00Z';
  const row = (more: object = {}) => ({ nodeId: 'nod_1', status: 'online', lastHeartbeatAt: heard, heartbeatAuthenticated: true, ...more });
  const after = (seconds: number, more = {}) => observedNode(row(more), new Date(Date.parse(heard) + seconds * 1000).toISOString());

  it('says online only for a fresh authenticated heartbeat in a current list', () => {
    expect(shownNodeStatus(after(5), true)).toBe('online');
    expect(shownNodeStatus(after(15), true)).toBe('online');
    expect(shownNodeStatus(after(16), true)).toBe('offline');
    expect(shownNodeStatus(after(5), false)).toBe('unknown');
    expect(shownNodeStatus(after(5, { heartbeatAuthenticated: false }), true)).toBe('unknown');
    expect(shownNodeStatus(observedNode(row()), true)).toBe('unknown');
    expect(shownNodeStatus(after(5, { lastHeartbeatAt: null }), true)).toBe('offline');
    for (const status of ['offline', 'draining', 'quarantined', 'lost', 'active'])
      expect(shownNodeStatus(after(5, { status }), false)).toBe(status);
  });

  it('shows it in the list, the detail and the overview', async () => {
    const list = (node: any, current: boolean) => show(<NodeList nodes={[node]} nodesCurrent={current} isLoading={false} error={null} />);
    const badge = () => at('node-status-badge-nod_1')!.textContent;
    await list(after(5), true);
    expect(badge()).toContain('ONLINE');
    await list(after(40), true);
    expect(badge()).toContain('OFFLINE');
    await list(after(5), false);
    expect(badge()).toContain('UNKNOWN');
    await show(<NodeDetail node={after(40)} onBack={() => {}} />);
    expect(at('node-detail-timeline-status')!.textContent).toBe('Heartbeat FAILED (OFFLINE)');
    const overview = (state: 'success' | 'error', seconds: number) => show(<ClusterOverview nodes={[{ ...after(seconds), resourceObservation: { projectId: 'prj_1', usage: null, issues: [] } as any }]} runs={[]}
      pendingApprovalsCount={0} onNavigate={() => {}} nodesState={state} lastFetchedAt={new Date()} />);
    await overview('success', 5);
    expect(badge()).toContain('ONLINE');
    expect(host.textContent).toContain('온라인 1/1대');
    await overview('success', 40);
    expect(badge()).toContain('OFFLINE');
    expect(host.textContent).toContain('온라인 0/1대');
    await overview('error', 5);
    expect(badge()).toContain('UNKNOWN');
    expect(host.textContent).not.toContain('온라인 1/1대');
  });
});

describe('registering a model version with the Run that made it', () => {
  const runs = [
    { id: 'run_ok', projectId: 'prj_1', state: 'succeeded' }, { id: 'run_bad', projectId: 'prj_1', state: 'failed' },
    { id: 'run_other', projectId: 'prj_2', state: 'succeeded' },
  ] as any;
  let sent: { body: any; key: string }[];
  beforeEach(() => {
    sent = [];
    vi.spyOn(client, 'apiClient').mockImplementation(async (path: string, init: any = {}) => {
      if (init.method === 'POST' && path.endsWith('/versions')) {
        sent.push({ body: JSON.parse(init.body), key: init.idempotencyKey });
        throw new Error('lost response');
      }
      return {} as never;
    });
  });
  const open = async () => {
    await show(<ModelLineageView projectId="prj_1" runs={runs} canApprove canRequest initialModelId="mdl_1" />);
    await click('tab-register');
    await set('input-register-version', '1.0.0');
    await set('input-register-sha256', 'a'.repeat(64));
  };

  it('offers only succeeded Runs of this project and says what registering without one means', async () => {
    await open();
    expect([...(at('select-register-run') as HTMLSelectElement).options].map((o) => o.value)).toEqual(['', 'run_ok']);
    expect(at('register-run-note')!.textContent).toContain('저장 모델 확정과 배포를 할 수 없습니다');
    await click('btn-register-version');
    expect(sent[0]!.body).toEqual({ version: '1.0.0', contentSha256: 'a'.repeat(64), byteSize: 0 });
  });

  it('sends the chosen Run and data version, with a new key for every change and the same key for a retry', async () => {
    await open();
    await click('btn-register-version');
    await set('select-register-run', 'run_ok');
    expect(at('register-run-note')!.textContent).not.toContain('할 수 없습니다');
    await click('btn-register-version');
    await click('btn-register-version');
    await set('input-register-dataset-version', ' dsv_1 ');
    await click('btn-register-version');
    expect(sent.map((s) => s.body.producedByRunId)).toEqual([undefined, 'run_ok', 'run_ok', 'run_ok']);
    expect(sent[3]!.body.lineage).toEqual([{ kind: 'dataset_version', subjectId: 'dsv_1' }]);
    expect(sent[1]!.body.lineage).toBeUndefined();
    expect(sent[1]!.key).toBe(sent[2]!.key);
    expect(new Set(sent.map((s) => s.key)).size).toBe(3);
  });

  it('does not send a Run of the project that was left', async () => {
    await open();
    await set('select-register-run', 'run_ok');
    await set('input-project-id', 'prj_2');
    expect((at('select-register-run') as HTMLSelectElement).value).toBe('');
    await click('btn-register-version');
    expect(sent[0]!.body.producedByRunId).toBeUndefined();
  });
});

describe('a stop receipt without an output file', () => {
  const RUN = 'run_0123456789ABCDEFGHJKMNPQRS';
  const PROJECT = 'prj_0123456789ABCDEFGHJKMNPQRS';
  const receipt = { receiptId: 'rcp_1', processStarted: true, exitCode: 3, reason: 'exited', finishedAt: '2026-12-31T00:00:15Z' };
  const result = (more: object = {}): any => ({
    source: 'execution-kernel', runId: RUN, projectId: PROJECT, state: 'failed', version: 6, attemptCount: 1, nodeId: 'nod_1', commandId: 'cmd_1',
    output: null, outputAbsentReason: 'No committed output for this attempt', evidence: null, stopReceipt: receipt, resourceReleasePending: false, ...more,
  });
  const serve = (value: any) => vi.spyOn(client, 'apiClient').mockImplementation(async (path: string) => {
    if (path.endsWith('/result')) return value;
    if (path.endsWith(`/runs/${RUN}`)) return { runId: RUN, projectId: PROJECT, state: 'failed', version: 6, attempt: 1 } as never;
    return { shards: [], attempts: [], artifacts: [], items: [] } as never;
  });
  const run = { id: RUN, projectId: PROJECT, state: 'failed', version: 6, attempt: 1 } as any;
  const studio = async () => {
    await show(<DeveloperStudio project={{ id: PROJECT, name: 'P', createdAt: '2026-12-31T00:00:00Z' }} nodes={[]} runs={[run]}
      currentUser={{ id: 'u', name: 'U', role: 'requester', tenantId: 't' }} initialStep={4} initialRunId={RUN} />);
    await act(async () => { await Promise.resolve(); });
  };

  it('keeps the exit code, the reason and the start in Studio and names the missing file apart', async () => {
    serve(result());
    await studio();
    expect(host.textContent).toContain('exitCode: 3');
    expect(at('studio-stop-receipt')!.textContent).toBe('프로세스 시작됨 · 멈춘 이유: 프로세스가 끝남');
    expect(at('studio-output-missing')!.textContent).toBe('결과 파일 없음');
  });

  it('says unknown in Studio only without a receipt', async () => {
    serve(result({ stopReceipt: null }));
    await studio();
    expect(host.textContent).toContain('exitCode: 미확인');
    expect(at('studio-stop-receipt')).toBeNull();
  });

  it('shows the same on the Run page', async () => {
    serve(result({ stopReceipt: { ...receipt, processStarted: false, exitCode: -1, reason: 'not_started' } }));
    await show(<RunDetail run={run} onBack={() => {}} />);
    expect(at('run-stop-receipt')!.textContent).toBe('종료 코드 -1 · 프로세스 시작되지 않음 · 멈춘 이유: 시작하기 전에 끝남 · 결과 파일 없음');
    act(() => root.unmount());
    root = createRoot(host);
    serve(result({ stopReceipt: null }));
    await show(<RunDetail run={run} onBack={() => {}} />);
    expect(at('run-stop-receipt')!.textContent).toBe('종료 코드 미확인 · 정지 영수증 없음 · 결과 파일 없음');
  });

  it('never calls a stopped process running in the receipt window', () => {
    expect(receiptOfResult(result())).toMatchObject({
      exitCode: 3, physicallyStopped: true, resourceReclaimed: true, verified: false, nodeId: 'nod_1', stoppedAt: receipt.finishedAt });
    expect(receiptOfResult(result({ resourceReleasePending: true }))!.resourceReclaimed).toBe(false);
    expect(receiptOfResult(result({ stopReceipt: null }))).toBeNull();
    expect(stopReasonText('timeout')).toBe('시간 제한');
    expect(stopReasonText('timeout', true)).toContain('실행 갱신 만료');
    expect(stopReasonText('new')).toContain('new');
  });
});

it('keeps the Git proposal number of one account from the next', async () => {
  const read = vi.spyOn(client, 'apiClient').mockResolvedValue({} as never);
  setSessionOwner({ id: 'usr_a', tenantId: 'ten_1' });
  sessionStorage.setItem(`workspace-git:${JSON.stringify([JSON.stringify(['ten_1', 'usr_a']), 'prj_1'])}`, 'op_a');
  await show(<GitReview projectId="prj_1" />);
  expect((host.querySelector('input') as HTMLInputElement).value).toBe('op_a');
  act(() => root.unmount());
  root = createRoot(host);
  read.mockClear();
  setSessionOwner({ id: 'usr_b', tenantId: 'ten_1' });
  await show(<GitReview projectId="prj_1" />);
  expect((host.querySelector('input') as HTMLInputElement).value).toBe('');
  expect(read).not.toHaveBeenCalled();
});
