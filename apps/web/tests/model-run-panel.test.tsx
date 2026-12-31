// @vitest-environment happy-dom
import React, { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { ModelRunPanel } from '../src/features/modelRuns/ModelRunPanel';
import { RunDetail } from '../src/features/runs/RunDetail';
import { modelRunRefusal, retryBlockText } from '../src/shared/api/modelRuns';
import { setSessionOwner } from '../src/shared/api/sessionOwner';
import { forgetAllStartIds } from '../src/shared/api/startRequestIds';

(globalThis as any).IS_REACT_ACT_ENVIRONMENT = true;

const body26 = '0123456789ABCDEFGHJKMNPQRS';
const projectId = `prj_${body26}`;
const workspaceId = `wsp_${body26}`;
const nodeId = `nod_${body26}`;
const parentId = `run_${body26}`;
const childId = `run_1${body26.slice(1)}`;
const tenantId = '123e4567-e89b-42d3-a456-426614174000';
const base = `/v1/projects/${projectId}`;
const python = '/usr/local/bin/python3';
const nodes = [{ id: nodeId, hostname: 'pc-one' }] as any;

const problem = (status: number, code: string, detail = 'refused') => ({
  type: 'about:blank', title: 'Refused', status, code, category: code.split('-')[0], detail,
  retryable: false, traceId: 'a'.repeat(32), causeRef: null, evidenceId: null,
});
type Answer = [number, unknown] | Error;
interface Sent { url: string; method: string; body: any; key: string | null }

let host: HTMLDivElement;
let root: Root;
let sent: Sent[];
let answers: Record<string, () => Answer>;
let approvalStatus: string;
let approvedBy: string[];
let runState: string;
let prepared: number;
let approvalExpires: string;
let held: Promise<void> | null;

const approval = () => ({
  approvalId: `apr_${body26}`, runId: childId, projectId, requesterId: 'me', actionDigest: 'a'.repeat(64),
  policyVersion: 'p:1', requiredApprovals: 2, status: approvalStatus, expiresAt: approvalExpires, runVersion: 3, approvedBy,
});
const run = (state = runState) => ({ runId: childId, tenantId, projectId, state, version: 4, attempt: 0, resourceReleasePending: false });
const readiness = (blockedBy: string[] = []) => ({
  projectId, workspaceId, canPrepare: !blockedBy.length, blockedBy, requiredApprovals: 2, objectiveRequired: false,
  profile: { name: 'p', nodeId, imageDigests: ['sha256:' + 'b'.repeat(64)], commands: ['/bin/sh', python], maxCpuMillis: 1000,
    maxMemoryBytes: 256 * 1024 ** 2, maxTimeoutSeconds: 12, renewable: false, maxSnapshotBytes: 1, maxContentBytes: 1 },
});

beforeEach(() => {
  forgetAllStartIds();
  setSessionOwner({ id: 'me', tenantId });
  host = document.createElement('div');
  document.body.appendChild(host);
  root = createRoot(host);
  sent = [];
  held = null;
  approvalStatus = 'pending'; approvedBy = []; runState = 'awaiting_approval'; prepared = 0;
  approvalExpires = new Date(Date.now() + 600_000).toISOString();
  answers = {
    eligibility: () => [404, problem(404, 'RES-0004')],
    prepare: () => {
      prepared += 1;
      return [201, { run: run(), approval: { ...approval(), approvedBy: undefined }, generation: 1, nodeId, snapshotId: 's',
        leases: [{ leaseId: 'l', expiresAt: new Date(Date.now() + 300_000).toISOString() }] }];
    },
    enqueue: () => { runState = 'scheduled'; approvalStatus = 'dispatched'; return [202, { runId: childId, commandId: 'c', accepted: true }]; },
    readiness: () => [200, readiness()],
    workspaces: () => [200, { projectId, workspaces: [{ projectId, workspaceId, name: 'space', status: 'ready' }] }],
  };
  vi.spyOn(globalThis, 'fetch').mockImplementation(async (input: any, options: any = {}) => {
    const url = String(input);
    const method = options.method ?? 'GET';
    sent.push({ url, method, body: options.body && JSON.parse(options.body), key: new Headers(options.headers).get('Idempotency-Key') });
    if (url.endsWith('/model-runs/prepare')) await held;
    const answer: Answer = url.includes('/model-retry-eligibility') ? answers.eligibility()
      : url.endsWith('/model-runs/prepare') ? answers.prepare()
        : url.endsWith('/model-enqueue') ? answers.enqueue()
          : url.includes('/start-readiness') ? answers.readiness()
            : url.endsWith('/workspaces') ? answers.workspaces()
              : url.includes('/approvals?runId=') ? [200, { items: [approval()], nextCursor: null }]
                : url === `${base}/runs/${childId}` ? [200, run()]
                  : [404, problem(404, 'RES-0004')];
    if (answer instanceof Error) throw answer;
    return new Response(JSON.stringify(answer[1]), {
      status: answer[0], headers: { 'Content-Type': answer[0] >= 400 ? 'application/problem+json' : 'application/json' },
    });
  });
});
afterEach(() => { act(() => root.unmount()); host.remove(); setSessionOwner(null); forgetAllStartIds(); vi.restoreAllMocks(); vi.useRealTimers(); });

const at = <T extends HTMLElement = HTMLElement>(id: string) => host.querySelector(`[data-testid="${id}"]`) as T | null;
const settle = () => act(async () => { for (let turn = 0; turn < 12; turn += 1) await new Promise((done) => setTimeout(done, 0)); });
const click = async (id: string) => { await act(async () => { at(id)!.click(); }); await settle(); };
const type = (id: string, value: string) => act(async () => {
  const field = at(id) as HTMLInputElement;
  Object.getOwnPropertyDescriptor(Object.getPrototypeOf(field), 'value')!.set!.call(field, value);
  field.dispatchEvent(new Event(field.tagName === 'SELECT' ? 'change' : 'input', { bubbles: true }));
});
const show = async (props: Partial<React.ComponentProps<typeof ModelRunPanel>> = {}) => {
  await act(async () => { root.render(<ModelRunPanel projectId={projectId} nodes={nodes} modelId="linear" modelVersion="1" {...props} />); });
  await settle();
};
const posts = (end: string) => sent.filter((item) => item.method === 'POST' && item.url.endsWith(end));
const prepareSample = async () => { await click('model-run-sample'); await click('model-run-prepare'); };
const button = (id: string) => at<HTMLButtonElement>(id)!;

describe('preparing a model run', () => {
  it('sends exactly what the server accepts and lets the server place the run', async () => {
    await show();
    await prepareSample();
    const [{ body, key, url }] = posts('/model-runs/prepare');
    expect(url).toBe(`${base}/model-runs/prepare`);
    expect(key).toMatch(/^model-run-prepare:/);
    expect(Object.keys(body).sort()).toEqual(['modelId', 'modelVersion', 'workload']);
    expect(body.workload).toMatchObject({
      tenantId, projectId, workspaceId, imageDigest: 'sha256:' + 'b'.repeat(64), timeoutSeconds: 12,
      resources: { cpuMillis: 500, memoryBytes: 128 * 1024 ** 2, gpuCount: 0, minVramBytes: 0 },
    });
    expect(body.workload.command[0]).toBe(python);
    expect(body.workload.command).toHaveLength(4);
    expect(body.workload).not.toHaveProperty('targetNodeId');
    expect(body.workload).not.toHaveProperty('workspaceStart');
    expect(at('model-run-node-placed')!.textContent).toBe('노드: pc-one (서버가 배치한 노드)');
  });

  it('names a node only when the user chose it', async () => {
    await show();
    await type('model-run-node', nodeId);
    await settle();
    await prepareSample();
    expect(posts('/model-runs/prepare')[0].body.workload.targetNodeId).toBe(nodeId);
    expect(at('model-run-node-placed')!.textContent).toContain('직접 고른 노드');
  });

  it('says before the button that two people approve and nothing repeats by itself', async () => {
    await show();
    expect(host.textContent).toContain('요청한 사람이 아닌 두 사람이 승인');
    expect(host.textContent).toContain('저절로 다시 실행되지 않습니다');
    expect(host.textContent).toContain('두 사람의 승인을 새로 받습니다');
    expect(host.textContent).not.toContain('자동 재시도');
  });

  it('repeats the same request when its answer was lost, and a changed one as a new request', async () => {
    await show();
    answers.prepare = () => new TypeError('connection lost');
    await prepareSample();
    expect(at('model-run-refusal')!.dataset.kind).toBe('unknown');
    await click('model-run-prepare');
    await type('model-run-cpu', '600');
    await click('model-run-prepare');
    const [first, second, third] = posts('/model-runs/prepare');
    expect(second.key).toBe(first.key);
    expect(second.body).toEqual(first.body);
    expect(third.key).not.toBe(first.key);
  });

  it('sends nothing for values the server would refuse', async () => {
    await show();
    await click('model-run-sample');
    await type('model-run-cpu', '1001');
    await act(async () => { host.querySelector<HTMLFormElement>('form')!.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true })); });
    await settle();
    expect(at('model-run-refusal')!.textContent).toContain('1~1000 mCPU');
    await type('model-run-cpu', '500');
    await type('model-run-args', '');
    await click('model-run-prepare');
    expect(at('model-run-refusal')!.dataset.kind).toBe('invalid');
    expect(posts('/model-runs/prepare')).toHaveLength(0);
  });
});

describe('a server that cannot run models', () => {
  const cases: Array<[string, Answer, string]> = [
    ['no model folder is configured', [503, problem(503, 'MODEL-0002', 'Local model execution is not configured')], '모델 실행이 설정되어 있지 않습니다'],
    ['the server is older', [404, { detail: 'Not Found' }], '서버 버전은 모델 실행을 지원하지 않습니다'],
    ['no execution is configured', [503, problem(503, 'SYS-0001', 'Workspace admission is not configured')], '작업 실행이 설정되어 있지 않습니다'],
    ['the server is down for a moment', [503, problem(503, 'SYS-0001', 'Service temporarily unavailable')], '확인하지 못했습니다'],
    ['the account may not ask', [403, problem(403, 'AUTH-0030')], '권한이 없습니다'],
  ];
  it.each(cases)('keeps the button off and says why when %s', async (_name, answer, text) => {
    answers.eligibility = () => answer;
    await show();
    expect(button('model-run-prepare').disabled).toBe(true);
    expect(at('model-run-unavailable')!.textContent).toContain(text);
    expect(at('model-run-args')).toBeNull();
    answers.eligibility = () => [404, problem(404, 'RES-0004')];
    await click('model-run-recheck');
    expect(button('model-run-prepare').disabled).toBe(false);
  });

  it('keeps the button off while the operator has stopped execution', async () => {
    answers.readiness = () => [200, readiness(['execution_stopped'])];
    await show();
    expect(button('model-run-prepare').disabled).toBe(true);
    expect(at('model-run-blocked')!.textContent).toContain('운영자가 새 실행을 멈춰');
  });

  it('leaves the decision to the server when only the default node is busy or away', async () => {
    answers.readiness = () => [200, readiness(['node_unavailable'])];
    await show();
    expect(button('model-run-prepare').disabled).toBe(false);
  });
});

describe('two approvals and the start', () => {
  it('lets the requester start only after two people approved', async () => {
    const approvals = vi.fn();
    await show({ onNavigateApproval: approvals });
    await prepareSample();
    expect(button('model-run-start').disabled).toBe(true);
    expect(at('model-run-cannot-start')!.textContent).toContain('지금 0명');
    await click('model-run-approvals');
    expect(approvals).toHaveBeenCalledWith(childId);
    approvedBy = ['alice'];
    await click('model-run-refresh');
    expect(at('model-run-votes')!.textContent).toContain('두 사람 중 1명');
    expect(button('model-run-start').disabled).toBe(true);
    approvedBy = ['alice', 'bob']; approvalStatus = 'approved';
    await click('model-run-refresh');
    expect(button('model-run-start').disabled).toBe(false);
    await click('model-run-start');
    const [start] = posts('/model-enqueue');
    expect(start.url).toBe(`${base}/runs/${childId}/model-enqueue`);
    expect(start.body).toEqual({ approvalId: `apr_${body26}` });
    expect(start.key).toBeTruthy();
    expect(at('model-run-state')!.textContent).toContain('노드는 아직 시작을 알리지 않았습니다');
    expect(at('model-run-start')).toBeNull();
  });

  it('does not offer the start to somebody else', async () => {
    approvedBy = ['alice', 'bob']; approvalStatus = 'approved';
    setSessionOwner({ id: 'alice', tenantId });
    await show();
    await type('model-run-open-id', childId);
    await click('model-run-open');
    expect(button('model-run-start').disabled).toBe(true);
    expect(at('model-run-cannot-start')!.textContent).toContain('준비한 사람만');
  });

  it('says that the approval time or the reserved place ran out instead of offering the start', async () => {
    approvedBy = ['alice', 'bob']; approvalStatus = 'approved';
    answers.prepare = () => [201, { run: run(), approval: approval(), generation: 1, nodeId, snapshotId: 's',
      leases: [{ leaseId: 'l', expiresAt: new Date(Date.now() - 1000).toISOString() }] }];
    await show();
    await prepareSample();
    expect(button('model-run-start').disabled).toBe(true);
    expect(at('model-run-cannot-start')!.textContent).toContain('예약 시간이 지났습니다');
    approvalExpires = new Date(Date.now() - 1000).toISOString();
    await click('model-run-refresh');
    expect(at('model-run-cannot-start')!.textContent).toContain('승인 시간이 지났습니다');
  });

  it('shows a refused start and goes on with the run the server reports', async () => {
    approvedBy = ['alice', 'bob']; approvalStatus = 'approved';
    answers.enqueue = () => [403, problem(403, 'AUTH-0031', 'Approval is expired, stale, or unavailable')];
    await show();
    await prepareSample();
    await click('model-run-start');
    expect(at('model-run-refusal')!.dataset.kind).toBe('approval-expired');
    expect(at('model-run-refusal')!.textContent).toContain('AUTH-0031');
  });
});

describe('repeating a failed model run by hand', () => {
  const failed = { id: parentId, projectId, state: 'failed', status: 'failed', version: 5, attempt: 1, createdAt: '2027-01-01T00:00:00Z' } as any;
  const openDetail = async (props: any = {}) => {
    await act(async () => { root.render(<RunDetail run={failed} nodes={nodes} onBack={() => {}} {...props} />); });
    await settle();
  };

  it('prepares a new run of the failed one from its detail and says it needs two new approvals', async () => {
    answers.eligibility = () => [200, { eligible: true, reason: null }];
    const refreshed = vi.fn();
    await openDetail({ onRefreshRun: refreshed });
    expect(sent.some((item) => item.url === `${base}/runs/${parentId}/model-retry-eligibility`)).toBe(true);
    expect(at('model-run-panel')!.textContent).toContain('재시도할 때마다 다시 준비하고 두 사람의 승인을 새로 받습니다');
    await prepareSample();
    const [{ body }] = posts('/model-runs/prepare');
    expect(Object.keys(body).sort()).toEqual(['parentRunId', 'workload']);
    expect(body.parentRunId).toBe(parentId);
    expect(refreshed).toHaveBeenCalled();
    expect(at('model-run-progress')!.dataset.runId).toBe(childId);
    expect(button('model-run-start').disabled).toBe(true);
    // Another screen and back: the prepared repeat is still there and no second one is offered.
    await act(async () => { root.render(<div />); });
    await openDetail();
    expect(at('model-run-progress')!.dataset.runId).toBe(childId);
    expect(at('model-run-prepare')).toBeNull();
    // The new run's own detail offers its start to the requester.
    await act(async () => { root.render(<RunDetail run={{ ...failed, id: childId, state: 'awaiting_approval' }} nodes={nodes} onBack={() => {}} />); });
    await settle();
    expect(at('model-run-start')).not.toBeNull();
  });

  it('shows the answer on the run that asked when another run was opened meanwhile', async () => {
    answers.eligibility = () => [200, { eligible: true, reason: null }];
    let finish!: () => void;
    held = new Promise<void>((done) => { finish = done; });
    await openDetail();
    await click('model-run-sample');
    await click('model-run-prepare');
    await openDetail({ run: { ...failed, id: `run_2${body26.slice(1)}` } });
    await act(async () => { finish(); });
    await settle();
    expect(at('model-run-progress')).toBeNull();
    expect(button('model-run-prepare').disabled).toBe(false);
    await openDetail();
    expect(at('model-run-progress')!.dataset.runId).toBe(childId);
    expect(prepared).toBe(1);
  });

  it('says nothing about models on the detail of another kind of run', async () => {
    answers.eligibility = () => [200, { eligible: false, reason: 'MODEL-0004' }];
    await openDetail();
    expect(at('model-run-panel')).toBeNull();
  });

  it('keeps the button off with the reason when the server does not allow the repeat', async () => {
    answers.eligibility = () => [200, { eligible: false, reason: 'MODEL-0007' }];
    await openDetail();
    expect(button('model-run-prepare').disabled).toBe(true);
    expect(at('model-run-unavailable')!.textContent).toContain('세 번까지인 한도');
  });

  it('starts from the values asked for the failed run and never repeats it unasked', async () => {
    await show();
    await prepareSample();
    runState = 'failed';
    await click('model-run-refresh');
    expect(host.textContent).toContain('저절로 다시 실행되지 않습니다');
    answers.eligibility = () => [200, { eligible: true, reason: null }];
    expect(posts('/model-runs/prepare')).toHaveLength(1);
    await click('model-run-repeat');
    expect((at('model-run-parent') as HTMLInputElement).value).toBe(childId);
    expect((at('model-run-args') as HTMLTextAreaElement).value).toContain('model/0000.bin');
    expect(posts('/model-runs/prepare')).toHaveLength(1);
    await click('model-run-prepare');
    expect(posts('/model-runs/prepare')[1].body.parentRunId).toBe(childId);
  });
});

describe('what a refusal says', () => {
  const refusal = (status: number, code: string, action: 'prepare' | 'enqueue' = 'prepare') =>
    modelRunRefusal({ problem: problem(status, code) }, action);
  it.each([
    [403, 'AUTH-0030', 'forbidden'], [403, 'AUTH-0011', 'forbidden'], [403, 'AUTH-0031', 'approval-expired'],
    [409, 'LEASE-0002', 'reservation-expired'], [409, 'AUTH-0032', 'conflict'], [409, 'GRAPH-0003', 'conflict'],
    [409, 'MODEL-0003', 'conflict'], [409, 'MODEL-0001', 'conflict'], [409, 'RES-0001', 'no-slot'], [409, 'RES-0003', 'no-slot'],
    [503, 'RES-0007', 'busy'], [409, 'RES-0007', 'busy'], [503, 'NODE-0050', 'busy'], [403, 'NODE-0050', 'forbidden'], [503, 'NODE-0030', 'unavailable'],
    [503, 'MODEL-0002', 'unavailable'], [409, 'AUTH-0061', 'unavailable'], [403, 'MODEL-0008', 'invalid'], [422, 'VAL-0003', 'invalid'],
    [500, 'SYS-0001', 'unknown'],
  ])('tells %i %s apart as %s and keeps the server answer', (status, code, kind) => {
    const said = refusal(status, code);
    expect(said.kind).toBe(kind);
    expect(said.detail).toBe(`[${status} ${code}] refused`);
    expect(said.title + said.advice).not.toMatch(/자동/);
  });

  it('asks the user, not the screen, to press again when there is no place', () => {
    expect(refusal(409, 'RES-0003').advice).toContain("'실행 준비' 단추를 직접 다시 누르세요");
    expect(refusal(503, 'NODE-0050', 'enqueue').advice).toContain("'모델 실행 시작' 단추를 직접 다시 누르세요");
  });

  it('keeps an unknown reason code readable for the operator', () => {
    expect(retryBlockText('NEW-0001')).toContain('(NEW-0001)');
  });
});
