// @vitest-environment happy-dom
// @ts-ignore
globalThis.IS_REACT_ACT_ENVIRONMENT = true;
import React, { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { describeRunFailureNotice, EvidenceViewer } from '@/features/evidence/EvidenceViewer';
import { RunDetail } from '@/features/runs/RunDetail';
import { RunList } from '@/features/runs/RunList';
import { awaitsReceipt, finishedRunText, OUTCOME_UNKNOWN, stopConfirmation } from '@/features/runs/stopReceipt';
import { DeveloperStudio } from '@/features/studio/DeveloperStudio';
import * as client from '@/shared/api/client';

const RUN = 'run_0123456789ABCDEFGHJKMNPQRS';
const PROJECT = 'prj_0123456789ABCDEFGHJKMNPQRS';
const receipt = { receiptId: 'rcp_1', processStarted: true, exitCode: 137, reason: 'cancelled', finishedAt: '2026-12-31T00:00:15Z' };
const result = (more: object = {}): any => ({
  source: 'execution-kernel', runId: RUN, projectId: PROJECT, state: 'cancelled', version: 6, attemptCount: 1, nodeId: 'nod_1', commandId: 'cmd_1',
  output: null, outputAbsentReason: 'No committed output for this attempt', stopReceipt: null, resourceReleasePending: true,
  evidence: { action: 'containment.kill-switch', result: 'denied' }, ...more,
});
const run = { id: RUN, projectId: PROJECT, state: 'cancelled', version: 6, attempt: 1 } as any;

let host: HTMLDivElement;
let root: Root;
let answer: any;
let reads: number;
beforeEach(() => {
  vi.useFakeTimers();
  host = document.createElement('div');
  document.body.appendChild(host);
  root = createRoot(host);
  reads = 0;
  vi.spyOn(client, 'apiClient').mockImplementation(async (path: string) => {
    if (path.endsWith('/result')) { reads += 1; return answer; }
    if (path.endsWith(`/runs/${RUN}`)) return { runId: RUN, projectId: PROJECT, state: answer.state, version: 6, attempt: 1 } as never;
    return { shards: [], attempts: [], artifacts: [], items: [] } as never;
  });
});
afterEach(() => { act(() => root.unmount()); host.remove(); vi.restoreAllMocks(); vi.useRealTimers(); });
const show = async (element: React.ReactElement) => {
  await act(async () => { root.render(element); });
  await act(async () => { await Promise.resolve(); });
};
const pass = (ms: number) => act(async () => { await vi.advanceTimersByTimeAsync(ms); });
const at = (id: string) => host.querySelector(`[data-testid="${id}"]`) as HTMLElement | null;
const detail = () => <RunDetail run={run} onBack={() => {}} />;
const studio = () => <DeveloperStudio project={{ id: PROJECT, name: 'P', createdAt: '2026-12-31T00:00:00Z' }} nodes={[]} runs={[run]}
  currentUser={{ id: 'u', name: 'U', role: 'requester', tenantId: 't' }} initialStep={4} initialRunId={RUN} />;

describe('a cancelled Run and the stop of its process are two things', () => {
  it.each([['run', detail], ['studio', studio]] as const)('changes to confirmed on the %s page when the receipt arrives', async (name, page) => {
    answer = result();
    await show(page());
    const badge = () => at(`${name}-stop-confirmation`);
    expect(badge()!.textContent).toBe('정지 확인 중');
    expect(at(`${name}-stop-confirmation-note`)!.textContent).toContain('실제로 멈췄는지는 아직 확인되지 않았습니다');
    await pass(6000);
    expect(badge()!.dataset.state).toBe('confirming');
    answer = result({ stopReceipt: receipt, resourceReleasePending: false });
    await pass(6000);
    expect(badge()!.textContent).toBe('정지 확인됨');
    expect(at(`${name}-stop-confirmation-note`)).toBeNull();
    const settled = reads;
    await pass(30000);
    expect(reads).toBe(settled);
  });

  it.each([['run', detail], ['studio', studio]] as const)('never promises on the %s page a receipt that a revoked Node cannot send', async (name, page) => {
    answer = result({ state: 'failed', evidence: { action: OUTCOME_UNKNOWN, result: 'failed' }, resourceReleasePending: false });
    await show(page());
    expect(at(`${name}-stop-confirmation`)!.textContent).toBe('정지 확인 못 함');
    expect(at(`${name}-stop-confirmation-note`)!.textContent).toMatch(/결과를 알 수 없습니다.*끝났을 수 있으며.*자동으로 다시 실행하지 않습니다/);
    expect(host.textContent).not.toContain('정지 영수증 대기 중');
    expect(host.textContent).not.toContain('정지 확인됨');
  });

  const lost = { instanceId: 'i', connectionState: 'lost', lastConfirmedAt: '2026-12-31T00:00:00Z',
    observedAt: '2026-12-31T00:01:00Z', totalNotAfter: '2026-12-31T01:00:00Z', stopCause: null };

  const unknown = { evidence: { action: OUTCOME_UNKNOWN, result: 'failed' } };
  // The Run was closed before, so the server keeps that evidence and adds the later record beside it.
  const later = { evidence: { action: 'containment.kill-switch', result: 'denied' }, outcomeUnknownEvidence: { action: OUTCOME_UNKNOWN, result: 'failed' } };

  it.each([
    ['run', detail, 'failed', unknown], ['studio', studio, 'failed', unknown],
    ['run', detail, 'cancelled', later], ['studio', studio, 'cancelled', later],
  ] as const)('stops reading on the %s page a long Run whose Node was revoked', async (name, page, state, recorded) => {
    answer = result({ state, ...recorded, longRun: lost });
    await show(page());
    expect(at(`${name}-stop-confirmation`)!.textContent).toBe('정지 확인 못 함');
    expect(at('long-run-stop-notice')!.textContent).toContain('실제로는 끝났을 수 있으며');
    expect(at('long-run-connection')!.textContent).toBe('제어 서버와 장비 연결 끊김');
    expect(at('long-run-waiting-node')).toBeNull();
    const settled = reads;
    await pass(30000);
    expect(reads).toBe(settled);
  });

  it.each([
    ['run', detail, 'failed', unknown], ['studio', studio, 'failed', unknown],
    ['run', detail, 'cancelled', later], ['studio', studio, 'cancelled', later],
  ] as const)('does not leave the last connection on the %s page once the stop cannot be confirmed', async (_name, page, state, recorded) => {
    // The server still says connected while the last permission to run has not expired.
    const connected = { ...lost, connectionState: 'connected' };
    answer = result({ state: 'running', evidence: null, longRun: connected });
    await show(page());
    expect(at('long-run-connection')!.textContent).toBe('제어 서버와 장비 연결됨');
    answer = result({ state, ...recorded, longRun: connected });
    await pass(6000);
    expect(at('long-run-connection')!.textContent).toBe('정지를 확인할 수 없어 연결 상태를 더 확인하지 않음');
    await pass(30000);
    expect(at('long-run-status-panel')!.textContent).not.toContain('연결됨');
  });

  it.each([['run', detail], ['studio', studio]] as const)('keeps reading on the %s page every other long Run without a receipt', async (name, page) => {
    // The server gave no reason, so the page does not guess that the Node was revoked.
    answer = result({ state: 'failed', evidence: { action: 'during-execution.renewal-authority-lost', result: 'failed' }, longRun: lost });
    await show(page());
    expect(at(`${name}-stop-confirmation`)!.textContent).toBe('정지 확인 중');
    const before = reads;
    await pass(30000);
    expect(reads).toBeGreaterThan(before + 3);
    answer = result({ state: 'failed', stopReceipt: receipt, resourceReleasePending: false, longRun: { ...lost, connectionState: 'ended', stopCause: 'cancelled' } });
    await pass(6000);
    expect(at(`${name}-stop-confirmation`)!.textContent).toBe('정지 확인됨');
    const settled = reads;
    await pass(30000);
    expect(reads).toBe(settled);
  });

  it('says nothing about a stop when nothing was sent to a Node or the Run is open', async () => {
    answer = result({ commandId: null, nodeId: null, resourceReleasePending: false });
    await show(detail());
    expect(at('run-stop-confirmation')).toBeNull();
    expect(stopConfirmation(result({ state: 'running' }))).toBeNull();
  });

  it('waits for the shards of a cancelled parent, which has no command of its own', () => {
    const parent = result({ commandId: null, nodeId: null });
    expect(stopConfirmation(parent)!.state).toBe('confirming');
    expect(awaitsReceipt(parent)).toBe(true);
    expect(finishedRunText(parent)).not.toContain('기기로 보내기 전에');
    expect(awaitsReceipt(result({ commandId: null, resourceReleasePending: false }))).toBe(false);
  });

  it('does not call a process stopped that never started', () => {
    expect(stopConfirmation(result({ stopReceipt: { ...receipt, processStarted: false, reason: 'not_started' } }))!.text).toBe('시작되지 않음 확인됨');
  });

  it('points from the list to the detail, only for a cancelled Run', async () => {
    await show(<RunList isLoading={false} runs={[run, { ...run, id: 'run_2', state: 'succeeded' }]} />);
    expect(at(`run-stop-elsewhere-${RUN}`)!.textContent).toBe('기기의 정지는 상세에서 확인');
    expect(at('run-stop-elsewhere-run_2')).toBeNull();
  });

  it('explains the unknown outcome in the evidence view, from either place', () => {
    for (const recorded of [unknown, later]) {
      expect(describeRunFailureNotice({ state: 'failed', ...recorded }).summary).toContain('실제로는 끝났을 수 있으며');
    }
  });

  it('shows it in the evidence view of a Run that a person had cancelled', async () => {
    answer = result({ evidence: { action: 'run.cancel', result: 'denied', evidenceId: 'evd_1' }, outcomeUnknownEvidence: later.outcomeUnknownEvidence });
    await show(<EvidenceViewer runId={RUN} projectId={PROJECT} onBack={() => {}} />);
    expect(host.textContent).toContain('실제로는 끝났을 수 있으며');
  });
});

describe('the evidence view says the same about the stop', () => {
  const OTHER = 'run_ZYXWVTSRQPNMKJHGFEDCBA9876';
  const viewer = (runId = RUN) => <EvidenceViewer runId={runId} projectId={PROJECT} onBack={() => {}} />;
  const badge = () => at('evidence-stop-confirmation');
  const long = (connectionState: string) => ({ instanceId: 'i', connectionState, lastConfirmedAt: '2026-12-31T00:00:00Z',
    observedAt: '2026-12-31T00:01:00Z', totalNotAfter: '2026-12-31T01:00:00Z', stopCause: 'cancelled' });
  const byPerson = { evidence: { action: 'run.cancel', result: 'denied', evidenceId: 'evd_1' } };
  const pending = () => result({ ...byPerson, longRun: long('connected') });
  const stopped = () => result({ ...byPerson, stopReceipt: receipt, resourceReleasePending: false, longRun: long('ended') });
  const refused = (status: number) => Promise.reject(new client.ApiError({ type: 'about:blank', title: 'x', status, detail: 'x' } as any));
  const noAnswer = () => { const gone = Promise.reject(new TypeError('Failed to fetch')); gone.catch(() => {}); return gone; };

  it('changes to confirmed while it stays open, then stops reading', async () => {
    answer = pending();
    await show(viewer());
    expect(badge()!.textContent).toBe('정지 확인 중');
    expect(at('evidence-long-run-notice')!.textContent).toBe('취소를 요청했고 장비 정지를 확인하는 중입니다.');
    await pass(6000);
    expect(badge()!.dataset.state).toBe('confirming');
    answer = stopped();
    await pass(6000);
    expect(badge()!.textContent).toBe('정지 확인됨');
    expect(at('evidence-long-run-notice')!.textContent).toBe('사용자가 작업을 취소했습니다.');
    const settled = reads;
    await pass(30000);
    expect(reads).toBe(settled);
  });

  it('says confirmed when it is opened after the receipt arrived', async () => {
    answer = stopped();
    await show(viewer());
    expect(badge()!.textContent).toBe('정지 확인됨');
  });

  it('does not say confirmed while the answer is late or after a read failed', async () => {
    answer = pending();
    await show(viewer());
    let arrive = (_: unknown) => {};
    answer = new Promise((resolve) => { arrive = resolve; });
    await pass(20000);
    expect(reads).toBe(2); // one read at a time
    expect(badge()!.textContent).toBe('정지 확인 중');
    answer = noAnswer();
    await act(async () => { arrive(pending()); });
    await pass(6000);
    expect(badge()!.textContent).toBe('정지 확인 중');
    expect(at('evidence-error-alert')!.textContent).toContain('마지막으로 읽은 값');
    answer = stopped();
    await pass(6000);
    expect(badge()!.textContent).toBe('정지 확인됨');
    expect(at('evidence-error-alert')).toBeNull();
  });

  it.each([401, 403, 404])('shows nothing it read before once the server refuses with %s', async (status) => {
    answer = pending();
    await show(viewer());
    answer = refused(status); answer.catch(() => {});
    await pass(6000);
    expect(badge()).toBeNull();
    expect(host.textContent).not.toContain('evd_1');
    expect(at('evidence-error-alert')).not.toBeNull();
    const settled = reads;
    await pass(30000);
    expect(reads).toBe(settled);
  });

  it('says nothing about the stop when the first read fails', async () => {
    answer = noAnswer();
    await show(viewer());
    expect(badge()).toBeNull();
    expect(at('evidence-error-alert')).not.toBeNull();
  });

  it('never gives one Run the receipt of another that answered late', async () => {
    let arrive = (_: unknown) => {};
    answer = new Promise((resolve) => { arrive = resolve; });
    await show(viewer());
    answer = { ...pending(), runId: OTHER };
    await show(viewer(OTHER));
    expect(badge()!.textContent).toBe('정지 확인 중');
    await act(async () => { arrive(stopped()); });
    expect(badge()!.textContent).toBe('정지 확인 중');
    // Nor while the next Run has not answered yet.
    answer = { ...stopped(), runId: OTHER };
    await pass(6000);
    expect(badge()!.textContent).toBe('정지 확인됨');
    answer = new Promise(() => {});
    await show(viewer(RUN));
    expect(badge()).toBeNull();
  });

  it('does not promise a receipt that a revoked Node cannot send', async () => {
    answer = result({ state: 'failed', evidence: { action: OUTCOME_UNKNOWN, result: 'failed' }, resourceReleasePending: false });
    await show(viewer());
    expect(badge()!.textContent).toBe('정지 확인 못 함');
    const settled = reads;
    await pass(30000);
    expect(reads).toBe(settled);
  });
});
