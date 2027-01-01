// @vitest-environment happy-dom
import React, { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { RunDetail } from '../src/features/runs/RunDetail';
import * as client from '../src/shared/api/client';
import * as artifactObservation from '../src/shared/api/runArtifactObservation';
import * as shardObservation from '../src/shared/api/shardObservation';

(globalThis as any).IS_REACT_ACT_ENVIRONMENT = true;

const SHA = 'a'.repeat(64);
const run = { id: 'run', projectId: 'project', state: 'succeeded', version: 1 } as any;
const pin = (artifactId: string) => ({
  artifactId, role: 'other', objectVersion: null, uri: `inv://${artifactId}`, checksumSha256: SHA, byteSize: 1 });
const answers: Record<string, unknown> = {
  '/result': {
    source: 'execution-kernel', runId: 'run', projectId: 'project', state: 'succeeded', version: 1, attemptCount: 1,
    stateUpdatedAt: '2026-12-31T00:00:00Z', sealed: true, executionConfirmed: true, commandId: 'cmd', nodeId: 'nod',
    stopReceipt: { receiptId: 'rcp', exitCode: 0, processStarted: true, reason: 'exited' }, evidence: null,
    completedAt: null, output: null, outputAbsentReason: null, resourceReleasePending: false, longRun: null },
  '/logs': { source: 'execution-kernel', runId: 'run', completedAt: null, stdout: 'printed before', stderr: '',
    redacted: false, truncated: false, absentReason: null },
  '/attempts': { source: 'execution-kernel', runId: 'run', count: 1, nextCursor: null, attempts: [{ attemptNumber: 1,
    startedAt: '2026-12-31T00:00:00Z', nodeId: 'nod_1', commandId: null, stopReceiptId: null, exitCode: 0, reason: 'exited',
    evidenceId: null }] },
  '/artifacts': { source: 'execution-kernel', runId: 'run', projectId: 'project', count: 1, verifiedCount: 1,
    completedAt: null, absentReason: null, nextCursor: null, artifacts: [{ path: 'before.txt', byteSize: 1,
      checksumSha256: SHA, evidenceId: null }] },
  '/record': { recordId: 'rec', runId: 'run', finalState: 'succeeded', terminationReason: 'completed', evidenceId: null,
    bundleId: null, bundleHash: null, workloadSpecSha256: SHA, componentVersions: {}, attemptCount: 1,
    sealedAt: '2026-12-31T00:00:00Z' },
  '/record/artifacts': { recordId: 'rec', runId: 'run', role: null, nextCursor: 'next', count: 1, items: [pin('art_1')] },
};
const problem = (status: number, code: string, detail: string) => new client.ApiError({
  type: 'about:blank', title: code, status, code, category: code.split('-')[0], detail, retryable: false,
  traceId: '0'.repeat(32), causeRef: null, evidenceId: null } as any);

const refusedDownload = (status: number, code: string, detail: string) => new Response(
  JSON.stringify(problem(status, code, detail).problem), { status, headers: { 'content-type': 'application/problem+json' } });
const REFUSALS: Record<number, [string, string, string]> = {
  401: ['AUTH-0001', 'Sign in again', '다시 로그인'],
  403: ['AUTH-0030', 'Project permission is unavailable', '볼 권한이 없습니다'],
  404: ['RES-0004', 'Run not found', '이 실행을 찾을 수 없습니다'],
};
const KEPT = ['printed before', 'before.txt', 'nod_1', 'art_1'];

let container: HTMLDivElement;
let root: Root;
let refused: number | null;
/** Requests whose answer waits until the test gives it. */
let held: Map<string, (() => void)[]>;
let requests: string[];
let state: string;

const byId = (id: string) => container.querySelector<HTMLElement>(`[data-testid="${id}"]`);
const press = (id: string) => act(async () => { byId(id)!.click(); });
const hold = (end: string) => { held.set(end, []); };
const release = async (end: string) => {
  const waiting = held.get(end)!;
  expect(waiting.length).toBeGreaterThan(0);
  held.delete(end);
  await act(async () => { waiting.forEach((go) => go()); });
};
const count = (end: string) => requests.filter((url) => url.endsWith(`/runs/run${end}`)).length;
const nothingStays = (status = 403) => {
  for (const text of KEPT) expect(container.textContent).not.toContain(text);
  expect(byId('run-stop-receipt')).toBeNull();
  expect(byId('run-result-error')!.textContent).toContain(REFUSALS[status]![2]);
  expect(byId('artifact-download-error')).toBeNull();
};
const open = () => act(async () => { root.render(<RunDetail run={{ ...run, state }} onBack={() => undefined} />); });

beforeEach(() => {
  refused = null;
  held = new Map();
  requests = [];
  state = 'succeeded';
  container = document.createElement('div');
  document.body.appendChild(container);
  root = createRoot(container);
  vi.spyOn(client, 'apiClient').mockImplementation(async (url: string) => {
    requests.push(url.split('?')[0]!);
    // What the server decides, it decides when it is asked; the answer may come later.
    const refusal = refused;
    const path = url.split('?')[0]!;
    const waiting = [...held].find(([end]) => path.endsWith(`/runs/run${end}`))?.[1];
    if (waiting) await new Promise<void>((go) => { waiting.push(go); });
    if (refusal) throw problem(refusal, REFUSALS[refusal]![0], REFUSALS[refusal]![1]);
    const key = Object.keys(answers).sort((a, b) => b.length - a.length).find((end) => path.endsWith(`/runs/run${end}`));
    if (key === '/result') return { ...(answers[key] as object), state } as any;
    if (key) return answers[key] as any;
    throw problem(404, 'RES-0004', 'No context bundle for this run.');
  });
});
afterEach(() => {
  act(() => root.unmount());
  container.remove();
  client.onUnauthorized(null);
  vi.useRealTimers();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe.each([401, 403, 404])('a Run whose reads are refused with %i', (status) => {
  beforeEach(open);

  it.each([
    ['logs', 'attempts', 'run-log-stdout', 'run-logs-error', 'run-logs-earlier'],
    ['attempts', 'logs', 'run-attempt-row-1', 'run-attempts-error', 'run-attempts-earlier'],
    ['artifacts', 'logs', 'artifact-row-before.txt', 'artifacts-error', 'run-artifacts-earlier'],
  ])('hides what the %s tab read before and says only why', async (tab, other, kept, error, earlier) => {
    await press(`tab-${tab}`);
    expect(byId(kept)).not.toBeNull();
    expect(byId('run-stop-receipt')).not.toBeNull();
    await press(`tab-${other}`);
    refused = status;
    await press(`tab-${tab}`);
    expect(byId(kept)).toBeNull();
    expect(byId(earlier)).toBeNull();
    nothingStays(status);
    expect(byId(error)!.textContent).toContain(REFUSALS[status]![2]);
    // Nor does what another tab had read come back.
    await press(`tab-${other}`);
    nothingStays(status);
    // With access again, the same tab shows the current answer.
    refused = null;
    await press(`tab-${tab}`);
    expect(byId(kept)).not.toBeNull();
    expect(byId(error)).toBeNull();
  });

  it('hides the file list when a download is refused, but keeps it when the download only failed', async () => {
    await press('tab-artifacts');
    vi.stubGlobal('fetch', vi.fn(async () => new Response('', { status: 503 })));
    await press('download-artifact-before.txt');
    expect(byId('artifact-download-error')!.textContent).toContain('503');
    expect(byId('artifact-row-before.txt')).not.toBeNull();
    const signedOut = vi.fn();
    client.onUnauthorized(signedOut);
    vi.stubGlobal('fetch', vi.fn(async () => refusedDownload(status, REFUSALS[status]![0], REFUSALS[status]![1])));
    await press('download-artifact-before.txt');
    expect(byId('artifact-row-before.txt')).toBeNull();
    nothingStays(status);
    expect(byId('artifacts-error')!.textContent).toContain(REFUSALS[status]![2]);
    // A download does not go through apiClient, yet an expired login ends the session all the same.
    expect(signedOut).toHaveBeenCalledTimes(status === 401 ? 1 : 0);
  });

  it.each(['seal-verify-btn-art_1', 'seal-artifacts-next-page-btn', 'seal-record-refresh-btn'])(
    'hides the sealed record when %s is refused', async (button) => {
      await press('tab-seal');
      expect(byId('seal-artifact-row-art_1')).not.toBeNull();
      refused = status;
      await press(button);
      expect(byId('seal-artifact-row-art_1')).toBeNull();
      expect(byId('seal-record-id')).toBeNull();
      nothingStays(status);
      const banner = byId('seal-record-error-banner')!.textContent;
      expect(banner).toContain(REFUSALS[status]![2]);
      expect(banner).toContain(REFUSALS[status]![1]);
    });
});

describe.each([401, 403, 404])('a running Run whose own result is refused with %i', (status) => {
  beforeEach(async () => {
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] });
    state = 'running';
    await open();
  });
  const nextResult = () => act(async () => { await vi.advanceTimersByTimeAsync(2000); });

  it('empties the open seal tab and the failed download, and asks no more', async () => {
    await press('tab-artifacts');
    vi.stubGlobal('fetch', vi.fn(async () => new Response('', { status: 503 })));
    await press('download-artifact-before.txt');
    expect(byId('artifact-download-error')).not.toBeNull();
    await press('tab-seal');
    expect(byId('seal-record-id')).not.toBeNull();
    refused = status;
    await nextResult();
    expect(byId('seal-record-id')).toBeNull();
    expect(byId('seal-record-error-banner')!.textContent).toContain(REFUSALS[status]![2]);
    nothingStays(status);
    const asked = count('/result');
    await act(async () => { await vi.advanceTimersByTimeAsync(120_000); });
    expect(count('/result')).toBe(asked);
    refused = null;
    await press('tab-artifacts');
    expect(byId('artifact-download-error')).toBeNull();
    // Opening the seal tab again asks again.
    await press('tab-seal');
    expect(byId('seal-record-id')).not.toBeNull();
  });
});

describe('an answer that arrives after access was lost', () => {
  beforeEach(async () => { vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] }); state = 'running'; });
  /** The next read of the result is refused while another read is still on its way. */
  const loseByResult = async () => {
    refused = 403;
    await act(async () => { await vi.advanceTimersByTimeAsync(2000); });
    nothingStays();
  };

  it.each([['logs', '/logs'], ['artifacts', '/artifacts'], ['attempts', '/attempts']])(
    'does not bring back the %s', async (tab, end) => {
      await open();
      hold(end);
      await press(`tab-${tab}`);
      await loseByResult();
      await release(end);
      nothingStays();
    });

  it('does not bring back the result, nor start reading it again', async () => {
    await open();
    hold('/result');
    await act(async () => { await vi.advanceTimersByTimeAsync(2000); });
    refused = 403;
    await press('tab-logs');
    nothingStays();
    await release('/result');
    nothingStays();
    const asked = count('/result');
    await act(async () => { await vi.advanceTimersByTimeAsync(120_000); });
    expect(count('/result')).toBe(asked);
  });

  it('does not bring back the result asked for when the network returned', async () => {
    state = 'succeeded';
    await open();
    await act(async () => { window.dispatchEvent(new Event('offline')); });
    hold('/result');
    await act(async () => { window.dispatchEvent(new Event('online')); });
    refused = 403;
    await press('tab-logs');
    await release('/result');
    nothingStays();
  });

  const shards = { parentRunId: 'run', planId: 'pln', allPhysicallyStopped: false,
    shards: [{ index: 0, runId: 'run', nodeId: 'nod_1', state: 'running', phase: 'running', evidenceId: null }] };
  it('does not bring back the shards', async () => {
    let give!: (view: any) => void;
    vi.spyOn(shardObservation, 'fetchShardObservationIfSplit').mockImplementation(() => new Promise((done) => { give = done; }));
    await open();
    await press('tab-shards');
    await loseByResult();
    await act(async () => { give(shards); });
    nothingStays();
  });

  it('does not open the stop receipt', async () => {
    state = 'succeeded';
    const rows = shardObservation.shardRows;
    vi.spyOn(shardObservation, 'fetchShardObservationIfSplit').mockResolvedValue(shards as any);
    vi.spyOn(shardObservation, 'shardRows').mockImplementation((view) => rows(view).map((row) => ({ ...row, receiptId: 'rcp_1' })));
    await open();
    await press('tab-shards');
    hold('/result');
    await press('inspect-receipt-rcp_1');
    refused = 403;
    await press('tab-logs');
    await release('/result');
    nothingStays();
    expect(container.querySelector('[role="dialog"]')).toBeNull();
  });

  it('does not save the file of a download', async () => {
    const save = vi.spyOn(URL, 'createObjectURL').mockReturnValue('blob:x');
    let give!: () => void;
    vi.spyOn(artifactObservation, 'downloadAndVerifyArtifact').mockImplementation(() => new Promise((done) => {
      give = () => done({ blob: new Blob(['x']), fileName: 'before.txt', calculatedSha256: SHA, expectedSha256: SHA, integrity: 'verified' });
    }));
    const settle = () => act(async () => { give(); });
    await open();
    await press('tab-artifacts');
    await press('download-artifact-before.txt');
    await settle();
    expect(save).toHaveBeenCalledTimes(1);
    await press('download-artifact-before.txt');
    await loseByResult();
    await settle();
    expect(save).toHaveBeenCalledTimes(1);
    nothingStays();
  });

  it.each([
    ['the record', '/record', null],
    ['its files', '/record/artifacts', null],
    ['the next files', '/record/artifacts', 'seal-artifacts-next-page-btn'],
    ['a file check', '/record/artifacts/art_1/verify', 'seal-verify-btn-art_1'],
    ['the context bundle', '/context-bundle', null],
  ])('does not bring back %s on the seal tab', async (_what, end, button) => {
    await open();
    if (!button) hold(end);
    await press('tab-seal');
    if (button) { hold(end); await press(button); }
    await loseByResult();
    expect(byId('seal-record-error-banner')!.textContent).toContain('볼 권한이 없습니다');
    await release(end);
    nothingStays();
    expect(byId('seal-record-id')).toBeNull();
    expect(byId('seal-record-error-banner')!.textContent).toContain('볼 권한이 없습니다');
  });
});

describe('a refusal that is about one part of the Run only', () => {
  beforeEach(open);

  it('keeps the page when a 404 does not come from the server itself', async () => {
    await press('tab-logs');
    await press('tab-attempts');
    const read = vi.mocked(client.apiClient).getMockImplementation()!;
    vi.mocked(client.apiClient).mockImplementation(async (url: string, init?: any) => {
      if (url.endsWith('/logs')) throw problem(404, 'NET-0404', '<html>not found</html>');
      return read(url, init);
    });
    await press('tab-logs');
    expect(byId('run-logs-earlier')).not.toBeNull();
    expect(byId('run-log-stdout')).not.toBeNull();
    expect(byId('run-stop-receipt')).not.toBeNull();
  });

  it('keeps the page when the Run is not sealed and has no context bundle', async () => {
    const record = answers['/record'];
    delete answers['/record'];
    const read = vi.mocked(client.apiClient).getMockImplementation()!;
    vi.mocked(client.apiClient).mockImplementation(async (url: string, init?: any) => {
      if (url.endsWith('/record')) throw problem(404, 'RES-0004', 'No sealed record for this run.');
      return read(url, init);
    });
    try {
      await press('tab-seal');
      expect(byId('seal-record-unsealed-notice')).not.toBeNull();
      expect(byId('seal-record-error-banner')).toBeNull();
      expect(byId('run-result-error')).toBeNull();
      expect(byId('run-stop-receipt')).not.toBeNull();
    } finally { answers['/record'] = record; }
  });

  it('keeps the file list when one file is not available', async () => {
    await press('tab-artifacts');
    vi.stubGlobal('fetch', vi.fn(async () => refusedDownload(404, 'RES-0004', 'Committed output file unavailable')));
    await press('download-artifact-before.txt');
    expect(byId('artifact-download-error')!.textContent).toContain('404');
    expect(byId('artifact-row-before.txt')).not.toBeNull();
  });

  it('says that the sealed files shown are an earlier answer when the next page only failed', async () => {
    await press('tab-seal');
    expect(byId('seal-artifacts-earlier')).toBeNull();
    const read = vi.mocked(client.apiClient).getMockImplementation()!;
    vi.mocked(client.apiClient).mockImplementation(async (url: string, init?: any) => {
      if (url.includes('/record/artifacts')) throw problem(503, 'SYS-0001', 'try again');
      return read(url, init);
    });
    await press('seal-artifacts-next-page-btn');
    expect(byId('seal-artifact-row-art_1')).not.toBeNull();
    expect(byId('seal-artifacts-earlier')!.textContent).toMatch(/이전에 읽은 값이며.*읽은 시각: (?!미확인)/);
    vi.mocked(client.apiClient).mockImplementation(read);
    await press('seal-artifacts-next-page-btn');
    expect(byId('seal-artifacts-earlier')).toBeNull();
    expect(byId('seal-artifacts-error')).toBeNull();
  });
});
