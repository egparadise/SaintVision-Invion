// @vitest-environment happy-dom
import React, { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { RunDetail } from '../src/features/runs/RunDetail';
import * as client from '../src/shared/api/client';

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
  traceId: 't', causeRef: null, evidenceId: null } as any);

describe('a Run that this person may no longer see', () => {
  let container: HTMLDivElement;
  let root: Root;
  let refused: boolean;

  beforeEach(async () => {
    refused = false;
    container = document.createElement('div');
    document.body.appendChild(container);
    root = createRoot(container);
    vi.spyOn(client, 'apiClient').mockImplementation(async (url: string) => {
      if (refused) throw problem(403, 'AUTH-0030', 'Project permission is unavailable');
      const path = url.split('?')[0]!;
      const key = Object.keys(answers).sort((a, b) => b.length - a.length).find((end) => path.endsWith(`/runs/run${end}`));
      if (key) return answers[key] as any;
      throw problem(404, 'RES-0004', 'No context bundle for this run.');
    });
    await act(async () => { root.render(<RunDetail run={run} onBack={() => undefined} />); });
  });
  afterEach(() => {
    act(() => root.unmount());
    container.remove();
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  const byId = (id: string) => container.querySelector<HTMLElement>(`[data-testid="${id}"]`);
  const press = (id: string) => act(async () => { byId(id)!.click(); });
  const nothingStays = () => {
    for (const text of ['printed before', 'before.txt', 'nod_1', 'art_1']) expect(container.textContent).not.toContain(text);
    expect(byId('run-stop-receipt')).toBeNull();
    expect(byId('run-result-error')!.textContent).toContain('볼 권한이 없습니다');
  };

  it.each([
    ['logs', 'attempts', 'run-log-stdout', 'run-logs-error', 'run-logs-earlier'],
    ['attempts', 'logs', 'run-attempt-row-1', 'run-attempts-error', 'run-attempts-earlier'],
    ['artifacts', 'logs', 'artifact-row-before.txt', 'artifacts-error', 'run-artifacts-earlier'],
  ])('hides what the %s tab read before and says only that there is no access', async (tab, other, kept, error, earlier) => {
    await press(`tab-${tab}`);
    expect(byId(kept)).not.toBeNull();
    expect(byId('run-stop-receipt')).not.toBeNull();
    await press(`tab-${other}`);
    refused = true;
    await press(`tab-${tab}`);
    expect(byId(kept)).toBeNull();
    expect(byId(earlier)).toBeNull();
    nothingStays();
    expect(byId(error)!.textContent).toContain('볼 권한이 없습니다');
    // Nor does what another tab had read come back.
    await press(`tab-${other}`);
    nothingStays();
    // With access again, the same tab shows the current answer.
    refused = false;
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
    vi.stubGlobal('fetch', vi.fn(async () => new Response('', { status: 403 })));
    await press('download-artifact-before.txt');
    expect(byId('artifact-row-before.txt')).toBeNull();
    nothingStays();
    expect(byId('artifacts-error')!.textContent).toContain('볼 권한이 없습니다');
  });

  it.each(['seal-verify-btn-art_1', 'seal-artifacts-next-page-btn', 'seal-record-refresh-btn'])(
    'hides the sealed record when %s is refused', async (button) => {
      await press('tab-seal');
      expect(byId('seal-artifact-row-art_1')).not.toBeNull();
      refused = true;
      await press(button);
      expect(byId('seal-artifact-row-art_1')).toBeNull();
      expect(byId('seal-record-id')).toBeNull();
      nothingStays();
      expect(byId('seal-record-error-banner')!.textContent).toContain('볼 권한이 없습니다');
    });
});
