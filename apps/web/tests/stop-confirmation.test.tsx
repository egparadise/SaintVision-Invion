// @vitest-environment happy-dom
// @ts-ignore
globalThis.IS_REACT_ACT_ENVIRONMENT = true;
import React, { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { describeRunFailureNotice } from '@/features/evidence/EvidenceViewer';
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

  it('explains the unknown outcome in the evidence view', () => {
    expect(describeRunFailureNotice({ state: 'failed', evidence: { action: OUTCOME_UNKNOWN, result: 'failed' } }).summary).toContain('실제로는 끝났을 수 있으며');
  });
});
