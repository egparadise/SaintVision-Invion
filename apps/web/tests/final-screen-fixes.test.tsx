// @vitest-environment happy-dom
// @ts-ignore
globalThis.IS_REACT_ACT_ENVIRONMENT = true;
import React, { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { AdminSecurityConsole } from '@/features/admin/AdminSecurityConsole';
import { ClusterOverview } from '@/features/dashboard/ClusterOverview';
import { GitReview } from '@/features/editor/GitReview';
import { ModelLineageView } from '@/features/mlops/ModelLineageView';
import { NodeDetail } from '@/features/nodes/NodeDetail';
import { NodeList } from '@/features/nodes/NodeList';
import { RunDetail } from '@/features/runs/RunDetail';
import { receiptOfResult, stopReasonText } from '@/features/runs/stopReceipt';
import { WebTerminal } from '@/features/terminal/WebTerminal';
import { DeveloperStudio } from '@/features/studio/DeveloperStudio';
import * as client from '@/shared/api/client';
import { observedNode, shownNodeStatus } from '@/shared/api/nodeObservation';
import { setSessionOwner } from '@/shared/api/sessionOwner';
import { classifyTerminalProblem } from '@/shared/api/terminalTicket';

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
    await set('input-register-bytesize', '42');
  };

  it('uses only a matching verified artifact from the selected Run', async () => {
    await open();
    vi.mocked(client.apiClient).mockResolvedValueOnce({
      source: 'execution-kernel', runId: 'run_ok', count: 2, verifiedCount: 2,
      artifacts: [
        { verified: true, checksumSha256: 'b'.repeat(64), byteSize: 5 },
        { verified: true, checksumSha256: 'a'.repeat(64), byteSize: 77 },
      ],
    });
    await set('select-register-run', 'run_ok');
    const size = at('input-register-bytesize') as HTMLInputElement;
    expect(size.value).toBe('77');
    expect(size.readOnly).toBe(true);
    await click('btn-register-version');
    expect(sent[0]!.body.byteSize).toBe(77);
    await set('input-register-sha256', 'c'.repeat(64));
    expect(size.value).toBe('');
    expect((at('btn-register-version') as HTMLButtonElement).disabled).toBe(true);
  });

  it('blocks missing, zero and unsafe sizes when the server cannot match the file', async () => {
    await open();
    await click('register-without-run');
    for (const size of ['', '0', '9007199254740992']) {
      await set('input-register-bytesize', size);
      const button = at('btn-register-version') as HTMLButtonElement;
      expect(button.disabled).toBe(true);
      await act(async () => { button.closest('form')!.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true })); });
      expect(sent).toEqual([]);
    }
  });

  it('offers only succeeded Runs of this project and says what registering without one means', async () => {
    await open();
    expect([...(at('select-register-run') as HTMLSelectElement).options].map((o) => o.value)).toEqual(['', 'run_ok']);
    expect(at('register-run-note')!.textContent).toContain('저장 모델 확정과 배포를 할 수 없습니다');
    expect(at('register-run-note')!.textContent).toContain('나중에 실행을 연결할 수도 없습니다');
    const button = at('btn-register-version') as HTMLButtonElement;
    expect(button.disabled).toBe(true);
    await act(async () => { button.closest('form')!.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true })); });
    expect(sent).toEqual([]);
    await click('register-without-run');
    expect(button.disabled).toBe(false);
    // The confirmation belongs to one file of one model.
    await set('input-register-sha256', 'b'.repeat(64));
    expect(button.disabled).toBe(true);
    await set('input-register-sha256', 'a'.repeat(64));
    await set('input-register-bytesize', '42');
    await click('btn-register-version');
    expect(sent[0]!.body).toEqual({ version: '1.0.0', contentSha256: 'a'.repeat(64), byteSize: 42 });
  });

  it('sends the chosen Run and data version, with a new key for every change and the same key for a retry', async () => {
    await open();
    await click('register-without-run');
    await click('btn-register-version');
    await set('select-register-run', 'run_ok');
    expect(at('register-without-run')).toBeNull();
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
    await set('input-register-bytesize', '42');
    expect((at('select-register-run') as HTMLSelectElement).value).toBe('');
    expect((at('btn-register-version') as HTMLButtonElement).disabled).toBe(true);
    await click('register-without-run');
    await click('btn-register-version');
    expect(sent[0]!.body.producedByRunId).toBeUndefined();
  });
  it.each([
    ['This model already has a version with that content digest.', '같은 파일이 이 모델에 이미 등록되어 있습니다'],
    ['This model already has a version with that name.', '같은 이름의 버전이 이미 있습니다'],
  ])('says which duplicate the server refused: %s', async (detail, text) => {
    vi.mocked(client.apiClient).mockRejectedValue(new client.ApiError({ type: 'about:blank', title: 'Conflict', status: 409,
      code: 'GRAPH-0002', category: 'GRAPH', detail, retryable: false, traceId: '0'.repeat(32), causeRef: null, evidenceId: null } as any));
    await open();
    await set('select-register-run', 'run_ok');
    await click('btn-register-version');
    expect(at('register-conflict-help')!.textContent).toContain(text);
    expect(at('problem-detail')!.textContent).toContain(detail);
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

  it('shows in Studio the receipt that arrives after the Run was cancelled before it started', async () => {
    vi.useFakeTimers();
    const refused = { source: 'execution-kernel', evidence: { action: 'before-execution.checkpoint-unsupported', result: 'denied' } };
    serve(result({ ...refused, state: 'cancelled', stopReceipt: null }));
    await studio();
    expect(host.textContent).toContain('정지 영수증 대기 중');
    expect(at('studio-not-started-reason')!.textContent).toContain('저장점을 지원하는 작업 이미지로 바꿔 달라고');
    const read = serve(result({ ...refused, state: 'cancelled', stopReceipt: { ...receipt, processStarted: false, exitCode: -1, reason: 'not_started' } }));
    await act(async () => { await vi.advanceTimersByTimeAsync(5000); });
    expect(host.textContent).toContain('exitCode: -1');
    expect(host.textContent).not.toContain('정지 영수증 대기 중');
    expect(at('studio-stop-receipt')!.textContent).toBe('프로세스 시작되지 않음 · 멈춘 이유: 시작하기 전에 끝남');
    const results = () => read.mock.calls.filter(([path]) => path.endsWith('/result')).length;
    const settled = results();
    await act(async () => { await vi.advanceTimersByTimeAsync(20000); });
    expect(results()).toBe(settled);
    vi.useRealTimers();
  });

  it('waits for no receipt when nothing was sent to a Node', async () => {
    serve(result({ state: 'cancelled', commandId: null, nodeId: null, stopReceipt: null }));
    await studio();
    expect(host.textContent).toContain('기기로 보내지 않아 정지 영수증이 없음');
    expect(host.textContent).not.toContain('정지 영수증 대기 중');
    act(() => root.unmount());
    root = createRoot(host);
    await show(<RunDetail run={run} onBack={() => {}} />);
    expect(at('run-stop-receipt')!.textContent).toBe('기기로 보내기 전에 끝나 정지 영수증이 없음 · 결과 파일 없음');
  });

  it('says that a Run waits for its Node, not that it failed, and offers to cancel', async () => {
    const lost = { state: 'running', stopReceipt: null, longRun: { instanceId: 'i', connectionState: 'lost',
      lastConfirmedAt: '2026-12-31T00:00:00Z', observedAt: '2026-12-31T00:01:00Z', totalNotAfter: '2026-12-31T01:00:00Z', stopCause: null } };
    vi.spyOn(client, 'apiClient').mockImplementation(async (path: string) => (path.endsWith('/result') ? result(lost)
      : path.endsWith(`/runs/${RUN}`) ? { runId: RUN, projectId: PROJECT, state: 'running', version: 6, attempt: 1 }
      : { shards: [], attempts: [], artifacts: [], items: [] }) as never);
    const running = { ...run, state: 'running' };
    await show(<RunDetail run={running} onBack={() => {}} onCancelRun={vi.fn()} />);
    expect(at('long-run-waiting-node')!.textContent).toMatch(/돌아오기를 기다리는 중.*멈췄는지는 다시 연결된 뒤에 확인됩니다.*취소할 수 있습니다/);
    expect(at('long-run-waiting-node')!.textContent).not.toContain('뜻이 아닙니다');
    expect(at('run-detail-status-badge')!.textContent).not.toContain('FAILED');
    expect(at('run-stop-receipt')).toBeNull();
    act(() => root.unmount());
    root = createRoot(host);
    await studio();
    expect(at('long-run-waiting-node')!.textContent).toMatch(/돌아오기를 기다리는 중.*멈췄는지는 다시 연결된 뒤에 확인됩니다.*취소할 수 있습니다/);
    expect(at('long-run-waiting-node')!.textContent).not.toContain('뜻이 아닙니다');
  });

  it('explains on the Run page why the work was not started', async () => {
    serve(result({ state: 'cancelled', evidence: { action: 'before-execution.checkpoint-unsupported', result: 'denied' } }));
    await show(<RunDetail run={{ ...run, state: 'cancelled' }} onBack={() => {}} />);
    expect(at('run-not-started-reason')!.textContent).toContain('inv-checkpoint-v1.enabled');
    serve(result({ state: 'cancelled', evidence: { action: 'before-execution.transmission-refused', result: 'denied' } }));
    act(() => root.unmount());
    root = createRoot(host);
    await show(<RunDetail run={{ ...run, state: 'cancelled' }} onBack={() => {}} />);
    expect(at('run-not-started-reason')!.textContent).not.toContain('저장점');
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
    expect(stopReasonText('recovered')).toContain('종료 원인 미확인');
    expect(stopReasonText('recovered', true)).not.toContain('다시 시작');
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

describe('the administrator console tells only what was read recently', () => {
  const NODE = 'nod_0123456789ABCDEFGHJKMNPQRS';
  const heard = '2026-12-31T00:00:00Z';
  const node = (seconds: number, status = 'online') => observedNode(
    { nodeId: NODE, status, lastHeartbeatAt: heard, heartbeatAuthenticated: true }, new Date(Date.parse(heard) + seconds * 1000).toISOString());
  let gate: () => Promise<any>;
  let gateNode: string | null = null;
  const view = (killSwitchActive: boolean, version: number) => ({ nodeId: null, version, killSwitchActive,
    nodeStatus: null, activeLeases: 0, pendingDeliveries: 0, unsettledRuns: 0, settled: true });
  beforeEach(() => {
    vi.useFakeTimers();
    gate = async () => view(false, 3);
    vi.spyOn(client, 'apiClient').mockImplementation(async (path: string) =>
      path === '/v1/operations/kill-switch' ? gate()
        : path.includes('nod_') && gateNode ? { ...view(false, 1), nodeId: NODE, nodeStatus: gateNode } : { items: [] } as any);
  });
  afterEach(() => { vi.useRealTimers(); });
  const user = { id: 'usr_1', name: 'U', role: 'admin', tenantId: 'ten_1' };
  const console_ = (n: any, current = true) => show(<AdminSecurityConsole nodes={[n]} nodesCurrent={current} currentUser={user} />);
  const pass = (ms: number) => act(async () => { await vi.advanceTimersByTimeAsync(ms); });
  const gateText = () => at('backend-kill-switch-status')!.textContent!;

  it('calls only a connected Node available in the drain tab', async () => {
    await console_(node(5));
    await act(async () => { [...host.querySelectorAll('button')].find((b) => b.textContent!.includes('노드 Drain 통제'))!.click(); });
    const state = () => at(`node-control-state-${NODE}`)!.textContent;
    expect(state()).toBe('사용 가능');
    await console_(node(40));
    expect(state()).toBe('오프라인');
    await console_(node(40, 'active'));
    expect(state()).toBe('오프라인');
    await console_(node(5), false);
    expect(state()).toBe('상태 미확인');
    // A control read earlier as online does not outvote the list.
    gateNode = 'online';
    await console_(node(5, 'offline'));
    await act(async () => { at(`read-control-btn-${NODE}`)!.click(); });
    expect(state()).toBe('오프라인');
  });

  it('reads the emergency stop again and shows when it was read', async () => {
    await console_(node(5));
    expect(gateText()).toContain('INACTIVE (v3)');
    expect(gateText()).toMatch(/읽은 시각: .*\d/);
    gate = async () => view(true, 4);
    await pass(10_000);
    expect(gateText()).toContain('🚨 ACTIVE (v4)');
  });

  it('says unknown, not off, after a failed or a missing answer', async () => {
    await console_(node(5));
    gate = async () => { throw new Error('offline'); };
    await pass(10_000);
    expect(gateText()).toContain('알 수 없음 · 조회 실패');
    expect(gateText()).not.toContain('INACTIVE');
    gate = async () => view(false, 3);
    await pass(10_000);
    expect(gateText()).toContain('INACTIVE (v3)');
    gate = () => new Promise(() => {});
    await pass(40_000);
    expect(gateText()).toContain('알 수 없음 · 최근 상태를 읽지 못함');
    expect(gateText()).not.toContain('INACTIVE');
  });

  it('keeps a newer answer when an older one arrives late', async () => {
    let late!: (value: any) => void;
    gate = () => new Promise((resolve) => { late = resolve; });
    await console_(node(5));
    gate = async () => view(true, 4);
    await pass(10_000);
    await act(async () => { late(view(false, 3)); });
    expect(gateText()).toContain('🚨 ACTIVE (v4)');
  });
});

it.each([
  [403, 'AUTH-0070', 'Terminal Node is unavailable', true], [503, 'SYS-0001', 'Database unavailable', false],
] as const)('adds the refusal line only to a refusal (%i)', async (status, code, detail, refused) => {
  vi.spyOn(client, 'apiClient').mockRejectedValue(new client.ApiError({ type: 'about:blank', title: 'x', status, code,
    category: code.split('-')[0], detail, retryable: false, traceId: '0'.repeat(32), causeRef: null, evidenceId: null } as any));
  await show(<WebTerminal workspaceId="wsp_0123456789ABCDEFGHJKMNPQRS" commandId="66666666-6666-4666-8666-666666666666" />);
  await act(async () => { await new Promise((resolve) => setTimeout(resolve, 60)); });
  expect(at('terminal-error-alert')!.textContent).toContain(detail);
  expect(host.textContent!.includes('보안 거부')).toBe(refused);
  expect(host.textContent).not.toContain('승인되지 않은 명령이거나');
});

it('names the terminal refusal by the reason the server gave', () => {
  const refused = (detail: string) => classifyTerminalProblem(new client.ApiError({ type: 'about:blank', title: 'Forbidden', status: 403,
    code: 'AUTH-0070', category: 'AUTH', detail, retryable: false, traceId: '0'.repeat(32), causeRef: null, evidenceId: null } as any)).message;
  expect(refused('Command has no explicit terminal capability')).toContain('터미널 없이 시작됐습니다');
  expect(refused('Terminal execution deadline reached')).toContain('허용된 시간이 끝났습니다');
  expect(refused('Current terminal requester required')).toContain('요청한 사람만');
  expect(refused('Something new')).toBe('[AUTH-0070 터미널 열기 거부]: Something new');
});

describe('the start of an approved Run is not accepted', () => {
  const RUN = 'run_0123456789ABCDEFGHJKMNPQRS';
  const PROJECT = 'prj_0123456789ABCDEFGHJKMNPQRS';
  const refusal = (status: number, code: string, detail: string, retryable: boolean) => new client.ApiError({ type: 'about:blank',
    title: 'x', status, code, category: code.split('-')[0], detail, retryable, traceId: '0'.repeat(32), causeRef: null, evidenceId: null } as any);
  let state: string;
  let posts: { key: string; body: string }[];
  let answer: () => unknown;
  const open = async () => {
    state = 'awaiting_approval';
    posts = [];
    const run = () => ({ runId: RUN, projectId: PROJECT, state, version: state === 'awaiting_approval' ? 4 : 5, attempt: 0 });
    vi.spyOn(client, 'apiClient').mockImplementation(async (path: string, init: any = {}) => {
      if (path.endsWith('/start/enqueue')) {
        posts.push({ key: init.idempotencyKey, body: init.body });
        return answer() as never;
      }
      if (path.endsWith('/start')) return { startId: 'st_1', run: run(), workload: { workspaceId: 'wsp_1' }, frozenFiles: [],
        approval: { approvalId: 'apr_1', status: state === 'awaiting_approval' ? 'approved' : 'dispatched' } } as never;
      if (path.endsWith(`/runs/${RUN}`)) return run() as never;
      if (path.endsWith('/result')) return {} as never;
      return { shards: [], items: [] } as never;
    });
    await show(<DeveloperStudio project={{ id: PROJECT, name: 'P', createdAt: '2026-12-31T00:00:00Z' }} nodes={[]}
      runs={[{ id: RUN, projectId: PROJECT, state: 'awaiting_approval', version: 4, attempt: 0 } as any]}
      currentUser={{ id: 'u', name: 'U', role: 'requester', tenantId: 't' }} initialStep={4} initialRunId={RUN} />);
    await click('studio-start-approval-refresh');
  };
  const press = () => click('studio-start-enqueue-button');
  const error = () => at('studio-start-error');

  it('says that a busy server may be asked again, and asks with the same request', async () => {
    await open();
    answer = () => { throw refusal(503, 'NODE-0050', 'Node observation capacity reached', true); };
    await press();
    expect(error()!.getAttribute('role')).toBe('alert');
    expect(error()!.textContent).toContain('실행 시작이 접수되지 않았습니다');
    expect(error()!.textContent).toContain('잠시 뒤');
    expect(error()!.textContent).toContain('[503 NODE-0050] Node observation capacity reached');
    answer = () => { state = 'scheduled'; return { startId: 'st_1', runId: RUN, commandId: 'cmd_1', accepted: true }; };
    await press();
    expect(error()).toBeNull();
    expect(posts).toHaveLength(2);
    expect(posts[1]).toEqual(posts[0]);
    expect(host.textContent).toContain('서버가 시작 요청을 접수했습니다');
  });

  it.each([
    [403, 'AUTH-0030', '권한이 없습니다'], [409, 'GRAPH-0003', '승인 상태 다시 확인'],
  ])('does not suggest pressing again after a final refusal (%i)', async (status, code, text) => {
    await open();
    answer = () => { throw refusal(status, code, 'server reason', false); };
    await press();
    expect(error()!.textContent).toContain('실행 시작이 거절됐습니다');
    expect(error()!.textContent).toContain(text);
    expect(error()!.textContent).toContain('server reason');
    expect(error()!.textContent).not.toContain('잠시 뒤');
  });

  it('finds a request that was accepted although its answer was lost', async () => {
    await open();
    answer = () => { state = 'scheduled'; throw new TypeError('Failed to fetch'); };
    await press();
    expect(error()).toBeNull();
    expect(posts).toHaveLength(1);
    expect(host.textContent).toContain('시작을 이미 접수했습니다');
  });

  it('says that it does not know when nothing was accepted and no answer came', async () => {
    await open();
    answer = () => { throw new TypeError('Failed to fetch'); };
    await press();
    expect(error()!.textContent).toContain('접수됐는지 확인하지 못했습니다');
    expect(error()!.textContent).toContain('실행이 하나 더 만들어지지 않습니다');
  });
});

describe('Studio opened on one Run', () => {
  const PROJECT = 'prj_0123456789ABCDEFGHJKMNPQRS';
  const row = (id: string, version = 1) => ({ id, projectId: PROJECT, state: 'failed', version, attempt: 1 }) as any;
  const studio = (runs: any[], initialRunId: string) => show(<DeveloperStudio project={{ id: PROJECT, name: 'P', createdAt: '2026-12-31T00:00:00Z' }}
    nodes={[]} runs={runs} currentUser={{ id: 'u', name: 'U', role: 'requester', tenantId: 't' }} initialStep={4} initialRunId={initialRunId} />);
  const step = () => host.querySelector('[role="tab"][aria-selected="true"]')!.getAttribute('data-testid');

  it('leaves the person at the step they chose when the Run list is read again', async () => {
    vi.spyOn(client, 'apiClient').mockResolvedValue({ shards: [], items: [], artifacts: [] } as never);
    await studio([row('run_old')], 'run_old');
    expect(step()).toBe('studio-stepper-step-4');
    await click('studio-stepper-step-1');
    await studio([row('run_old', 2)], 'run_old');
    expect(step()).toBe('studio-stepper-step-1');
    // Another Run opened from its page is still followed.
    await studio([row('run_old', 2), row('run_other')], 'run_other');
    expect(step()).toBe('studio-stepper-step-4');
    expect(host.textContent).toContain('run_other');
  });
});
