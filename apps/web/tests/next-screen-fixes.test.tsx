// @vitest-environment happy-dom
// @ts-ignore
globalThis.IS_REACT_ACT_ENVIRONMENT = true;
import React, { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { sharedTotal } from '@/features/dashboard/CanonicalClusterResources';
import { describeRunFailureNotice, getEvidenceIntegrityConfig } from '@/features/evidence/EvidenceViewer';
import { RunDetail } from '@/features/runs/RunDetail';
import { RunList } from '@/features/runs/RunList';
import { DeveloperStudio } from '@/features/studio/DeveloperStudio';
import * as client from '@/shared/api/client';
import { cancelProblem } from '@/shared/api/kernelMutations';
import * as shardObservation from '@/shared/api/shardObservation';
import { Header } from '@/shared/ui/Header';

const RUN = 'run_0123456789ABCDEFGHJKMNPQRS';
const PROJECT = 'prj_0123456789ABCDEFGHJKMNPQRS';
const refusal = (status: number, code: string, detail: string) => new client.ApiError({ type: 'about:blank', title: 'x', status, code,
  category: 'test', detail, retryable: false, traceId: '0'.repeat(32), causeRef: null, evidenceId: null } as any);

let host: HTMLDivElement;
let root: Root;
beforeEach(() => { host = document.createElement('div'); document.body.appendChild(host); root = createRoot(host); });
afterEach(() => { act(() => root.unmount()); host.remove(); vi.restoreAllMocks(); });
const show = (element: React.ReactElement) => act(async () => { root.render(element); });
const at = (id: string) => host.querySelector(`[data-testid="${id}"]`) as HTMLElement | null;
const press = (element: Element | null | undefined) => act(async () => { (element as HTMLElement).click(); });
const button = (text: string) => [...host.querySelectorAll('button')].find((b) => b.textContent!.includes(text));

let result: () => unknown;
let shards: () => unknown;
const serve = () => vi.spyOn(client, 'apiClient').mockImplementation(async (path: string) => {
  if (path.endsWith('/result')) return result() as never;
  if (path.endsWith('/shards')) return shards() as never;
  if (path.endsWith(`/runs/${RUN}`)) return { runId: RUN, projectId: PROJECT, state: 'failed', version: 6, attempt: 1 } as never;
  return { shards: [], attempts: [], artifacts: [], items: [] } as never;
});
const member = (phase: string) => ({ parentRunId: RUN, planId: 'pln_1', allPhysicallyStopped: phase === 'stopped',
  shards: [{ index: 0, runId: RUN, nodeId: 'nod_1', state: 'failed', phase, evidenceId: null }] });
const empty = { runId: RUN, projectId: PROJECT, state: 'failed', version: 6, attemptCount: 1, output: null, evidence: null,
  stopReceipt: null, resourceReleasePending: true };
const run = { id: RUN, projectId: PROJECT, state: 'failed', version: 6, attempt: 1 } as any;

describe('a Run that was never split into shards', () => {
  const notice = () => at('run-reclaim-notice');
  const noShards = () => { throw refusal(404, 'RES-0004', 'Shard parent not found'); };

  it('is not shown as a permission or connection problem', async () => {
    result = () => empty;
    shards = noShards;
    serve();
    await show(<RunDetail run={run} onBack={() => {}} />);
    expect(notice()).toBeNull();
    await press(at('tab-shards'));
    expect(host.textContent).toContain('샤드로 나누지 않은 실행입니다.');
    expect(host.textContent).not.toContain('샤드 상태가 확인되지 않았습니다.');
    expect(at('shard-aggregate-card')).toBeNull();
    expect(host.textContent).not.toMatch(/동작 중인 샤드 존재|실행\/수집 중/);
  });

  it.each([
    ['a refusal', () => { throw refusal(403, 'AUTH-0030', 'Project permission is unavailable'); }],
    ['a server fault', () => { throw refusal(500, 'SYS-0001', 'server fault'); }],
    ['a lost answer', () => { throw new TypeError('Failed to fetch'); }],
  ])('still shows %s', async (_name, answer) => {
    result = () => empty;
    shards = answer;
    serve();
    await show(<RunDetail run={run} onBack={() => {}} />);
    expect(notice()!.getAttribute('role')).toBe('alert');
    expect(notice()!.textContent).toContain('샤드 상태를 확인하지 못했습니다');
  });

  it('still shows the 404 of a Run this user cannot reach', async () => {
    result = () => empty;
    shards = noShards;
    const read = serve();
    const answer = read.getMockImplementation()!;
    read.mockImplementation(async (path: string, init?: any) => {
      if (path.endsWith(`/runs/${RUN}`)) throw refusal(404, 'RES-0004', 'Run not found');
      return answer(path, init);
    });
    await show(<RunDetail run={run} onBack={() => {}} />);
    expect(notice()!.getAttribute('role')).toBe('alert');
  });
});

describe('reading the stop receipt', () => {
  const answers: [string, () => unknown, string, string][] = [
    ['403', () => { throw refusal(403, 'AUTH-0030', 'grant required'); }, 'alert', 'grant required (AUTH-0030)'],
    ['500', () => { throw refusal(500, 'SYS-0001', 'server fault'); }, 'alert', 'server fault (SYS-0001)'],
    ['a lost answer', () => { throw new TypeError('Failed to fetch'); }, 'alert', '서버의 응답을 받지 못했습니다'],
    ['no receipt', () => empty, 'status', '아직 발행되지 않았거나'],
  ];
  const check = (notice: Element | null, role: string, text: string) => {
    expect(notice?.getAttribute('role')).toBe(role);
    expect(notice!.textContent).toContain(text);
    if (role === 'alert') expect(notice!.textContent).not.toContain('아직 발행되지 않았거나');
  };

  it.each(answers)('tells %s apart in Studio', async (_name, answer, role, text) => {
    result = () => empty;
    shards = () => member('stopped');
    serve();
    await show(<DeveloperStudio project={{ id: PROJECT, name: 'P', createdAt: '2026-12-31T00:00:00Z' }} nodes={[]} runs={[run]}
      currentUser={{ id: 'u', name: 'U', role: 'requester', tenantId: 't' }} initialStep={4} initialRunId={RUN} />);
    result = answer;
    await press(at('inspect-receipt-btn'));
    check(at('studio-action-notice'), role, text);
    expect(at('receipt-modal')).toBeNull();
  });

  it.each(answers)('tells %s apart on the Run page', async (_name, answer, role, text) => {
    result = () => empty;
    shards = () => member('stopped');
    serve();
    // The shard view of the server names no receipt yet, so the row that would carry one is given here.
    const rows = shardObservation.shardRows;
    vi.spyOn(shardObservation, 'shardRows').mockImplementation((view) => rows(view).map((row) => ({ ...row, receiptId: 'rcp_1' })));
    await show(<RunDetail run={run} onBack={() => {}} />);
    await press(at('tab-shards'));
    const inspect = at('inspect-receipt-rcp_1');
    expect(inspect).not.toBeNull();
    result = answer;
    await press(inspect);
    check(at(`run-action-${role === 'alert' ? 'error' : 'info'}-notice`), role, text);
  });
});

it('colours the shard notice by what was learned', async () => {
  result = () => empty;
  shards = () => member('stopped');
  serve();
  await show(<RunDetail run={{ ...run, resourceReleasePending: true }} onBack={() => {}} />);
  const sync = async () => { await press(button('자원 회수 상태 동기화')); return at('run-reclaim-notice')!; };
  const seen = (notice: HTMLElement) => [notice.getAttribute('role'), notice.style.color];
  expect(seen(await sync())).toEqual(['status', 'var(--color-status-online)']);
  shards = () => member('running');
  expect(seen(await sync())).toEqual(['status', 'var(--color-text-secondary)']);
  shards = () => { throw new TypeError('Failed to fetch'); };
  expect(seen(await sync())).toEqual(['alert', 'var(--color-status-offline)']);
});

it('says why a cancellation was refused, and that it is unknown without an answer', () => {
  expect(cancelProblem(refusal(403, 'AUTH-0030', 'grant required'))).toBe('취소가 거절됐습니다: grant required (AUTH-0030)');
  expect(cancelProblem(refusal(409, 'GRAPH-0003', 'Run version differs'))).toContain('거절됐습니다: Run version differs (GRAPH-0003)');
  expect(cancelProblem(new TypeError('Failed to fetch'))).toBe('취소를 확인하지 못했습니다. 실행 상태를 새로고침한 뒤 확인하세요.');
  expect(cancelProblem(refusal(503, 'DB-0001', 'busy'))).toMatch(/^취소를 확인하지 못했습니다.*busy \(DB-0001\)$/);
  // These two may follow a send that was carried out, and the same key is kept for another try.
  for (const status of [408, 429])
    expect(cancelProblem(refusal(status, 'API-0001', 'later'))).toMatch(/^취소를 확인하지 못했습니다.*later \(API-0001\)$/);
  // A portal's error page is not shown as text.
  expect(cancelProblem(refusal(502, 'NET-0502', '<html>Bad Gateway</html>'))).toMatch(/서버 응답: HTTP 502$/);
  expect(cancelProblem(refusal(404, 'NET-0404', '<html>none</html>'))).toBe('취소가 거절됐습니다: HTTP 404');
});

it('drops a receipt answer when Studio shows another Run by then', async () => {
  shards = () => member('stopped');
  result = () => empty;
  serve();
  const OTHER = 'run_other';
  const studio = (initialRunId: string) => show(<DeveloperStudio project={{ id: PROJECT, name: 'P', createdAt: '2026-12-31T00:00:00Z' }} nodes={[]}
    runs={[run, { ...run, id: OTHER }]} currentUser={{ id: 'u', name: 'U', role: 'requester', tenantId: 't' }} initialStep={4} initialRunId={initialRunId} />);
  await studio(RUN);
  let answer!: (value: unknown) => void;
  result = () => new Promise((resolve) => { answer = resolve; });
  await press(at('inspect-receipt-btn'));
  result = () => empty; // what the other Run's own reads get
  await studio(OTHER);
  await act(async () => { answer(empty); });
  expect(at('studio-action-notice')).toBeNull();
  expect(at('receipt-modal')).toBeNull();
});

it('shows an unknown Run state as unknown', async () => {
  const row = (state: string) => show(<RunList isLoading={false} runs={[{ ...run, state, objective: 'o', requestedBy: 'u', createdAt: '2026-12-31T00:00:00Z' }]} />);
  for (const state of ['paused', 'constructor']) {
    await row(state);
    expect(host.querySelector('tbody')!.textContent).toContain(`알 수 없는 상태 (${state})`);
    expect(host.querySelector('tbody')!.textContent).not.toContain('초안');
  }
  await row('draft');
  expect(host.querySelector('tbody')!.textContent).toContain('초안');
});

it('does not add an empty quantity as zero', () => {
  expect(sharedTotal([{ offered: null }, { offered: null }], 'offered', 'cpu')).toBe('미확인');
  expect(sharedTotal([{ offered: 500 }, { offered: null }], 'offered', 'cpu')).toBe('일부 미확인');
  expect(sharedTotal([{ offered: 0 }, { offered: 0 }], 'offered', 'cpu')).toBe('0m');
  expect(sharedTotal([{ offered: 500 }, { offered: 250 }], 'offered', 'cpu')).toBe('750m');
});

it('names no cause for a failed Run beyond what was recorded', () => {
  expect(getEvidenceIntegrityConfig('RUN_FAILED').description).toBe('실행이 성공하지 못해 결과가 없습니다');
  expect(describeRunFailureNotice({ evidence: { result: 'failed', action: 'before-execution.admission-refused' } }).summary).toContain('노드에 보내기 전에');
  expect(describeRunFailureNotice({ evidence: { result: 'failed' }, stopReceipt: { processStarted: true, exitCode: 3 } }).summary).toContain('종료 코드 3');
});

it('uses the recorded interruption before inferring a cause from denial or exit code', () => {
  const lost = describeRunFailureNotice({
    evidence: { action: 'during-execution.renewal-authority-lost', result: 'denied' },
    stopReceipt: { processStarted: true, exitCode: 137 },
  });
  expect(lost.summary).toContain('계속 실행할 권한');
  expect(lost.detailPrefix).not.toContain('실행 전 거절');
  const unknown = describeRunFailureNotice({
    evidence: { action: 'during-execution.stop-cause-unknown', result: 'failed' },
    stopReceipt: { processStarted: true, exitCode: 0, reason: 'recovered' },
  });
  expect(unknown.summary).toContain('종료 원인을 확인할 수 없습니다');
  expect(unknown.summary).not.toContain('출력 검증');
});

it('says what the Gateway time measures', async () => {
  vi.spyOn(globalThis, 'fetch').mockResolvedValue(new Response('{}'));
  await show(<Header currentTheme="light" onToggleTheme={() => {}} activeTab="dashboard" onSelectTab={() => {}} />);
  expect(at('gateway-status-dot')!.parentElement!.title).toBe('제어 서버 응답 시간. DB와 실행 작업자는 확인하지 않음');
});

describe('Studio after a cancellation or a receipt', () => {
  const studio = (runs: any[], initialRunId = RUN) => show(<DeveloperStudio project={{ id: PROJECT, name: 'P', createdAt: '2026-12-31T00:00:00Z' }} nodes={[]}
    runs={runs} currentUser={{ id: 'u', name: 'U', role: 'requester', tenantId: 't' }} initialStep={4} initialRunId={initialRunId} />);
  const band = () => { const e = at('reclaim-notice-banner'); return e && [e.getAttribute('role'), e.style.color]; };

  it('tells why a cancellation did not go through', async () => {
    result = () => empty;
    shards = () => member('running');
    serve();
    const running = { ...run, state: 'running' };
    await studio([running]);
    const api = vi.mocked(client.apiClient);
    const rest = api.getMockImplementation()!;
    let failure: unknown = refusal(409, 'GRAPH-0003', 'Run version differs');
    api.mockImplementation(async (path: string, options?: any) => {
      if (path.endsWith('/cancel')) throw failure;
      return rest(path, options) as never;
    });
    const cancel = async () => {
      await press(button('즉시 취소 (Cancel)'));
      await press([...at('cancel-modal')!.querySelectorAll('button')].at(-1));
      expect(at('cancel-modal')).toBeNull();
      return at('studio-action-notice')!;
    };
    let notice = await cancel();
    expect(notice.getAttribute('role')).toBe('alert');
    expect(notice.textContent).toContain('취소가 거절됐습니다: Run version differs (GRAPH-0003)');
    failure = new TypeError('Failed to fetch');
    notice = await cancel();
    expect(notice.textContent).toContain('취소를 확인하지 못했습니다');
    expect(band()).toBeNull();
  });

  it('is green only when the release is confirmed', async () => {
    const receipt = { reason: 'exited', processStarted: true, exitCode: 0, finishedAt: '2026-12-31T00:00:00Z' };
    shards = () => member('stopped');
    result = () => empty;
    serve();
    await studio([run, { ...run, id: 'run_other' }]);
    result = () => ({ ...empty, stopReceipt: receipt });
    await press(at('inspect-receipt-btn'));
    expect(band()).toEqual(['status', 'var(--color-text-secondary)']);
    result = () => ({ ...empty, stopReceipt: receipt, resourceReleasePending: false });
    await press(at('inspect-receipt-btn'));
    expect(band()).toEqual(['status', 'var(--color-status-online)']);
    result = () => { throw refusal(500, 'SYS-0001', 'server fault'); };
    await press(at('inspect-receipt-btn'));
    expect(band()).toEqual(['alert', 'var(--color-status-offline)']);
    // It says nothing about another Run.
    await studio([run, { ...run, id: 'run_other' }], 'run_other');
    expect(band()).toBeNull();
  });
});
