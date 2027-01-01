// @vitest-environment happy-dom
import React, { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { RunDetail } from '../src/features/runs/RunDetail';
import * as client from '../src/shared/api/client';

(globalThis as any).IS_REACT_ACT_ENVIRONMENT = true;

const run = {
  id: 'run', projectId: 'project', state: 'failed', version: 1,
  objective: 'observed objective', frozenInputHash: 'f'.repeat(64),
} as any;

const result = {
  source: 'execution-kernel', runId: 'run', projectId: 'project', state: 'failed', version: 1,
  attemptCount: 1, stateUpdatedAt: '2026-12-31T00:00:00Z', sealed: false, executionConfirmed: false,
  commandId: null, nodeId: null, stopReceipt: null, evidence: null, completedAt: null,
  output: null, outputAbsentReason: null, resourceReleasePending: false, longRun: null,
};

describe('RunDetail server-only observation', () => {
  let container: HTMLDivElement;
  let root: Root;

  beforeEach(() => {
    container = document.createElement('div');
    document.body.appendChild(container);
    root = createRoot(container);
  });

  afterEach(() => {
    act(() => root.unmount());
    container.remove();
    vi.restoreAllMocks();
  });

  async function renderDetail(artifacts: unknown) {
    vi.spyOn(client, 'apiClient').mockImplementation(async (url: string) => {
      if (url.endsWith('/result')) return result as any;
      if (url.endsWith('/artifacts')) {
        if (artifacts instanceof Error) throw artifacts;
        return artifacts as any;
      }
      if (url.endsWith('/execution-limits')) return {} as any;
      return { shards: [] } as any;
    });
    await act(async () => {
      root.render(<RunDetail run={run} onBack={() => undefined} />);
      await Promise.resolve();
      await Promise.resolve();
    });
  }

  it('does not invent attempts, frozen size, node scores, or artifact links without responses', async () => {
    await renderDetail(new Error('artifact observation unavailable'));
    expect(container.textContent).toContain('Attempt 미관측 / 최대 미관측');
    expect(container.textContent).toContain('크기 미관측');
    expect(container.textContent).not.toContain('(0 B)');

    await act(async () => { container.querySelector<HTMLButtonElement>('[data-testid="tab-explain"]')!.click(); });
    expect(container.querySelector('[data-testid="run-explain-unavailable"]')?.textContent).toContain('제공하지 않았습니다');
    expect(container.textContent).not.toContain('94.2');
    expect(container.textContent).not.toContain('Node-01-WinMain');

    await act(async () => {
      container.querySelector<HTMLButtonElement>('[data-testid="tab-artifacts"]')!.click();
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(container.querySelector('[data-testid="artifacts-unavailable"]')).not.toBeNull();
    expect(container.textContent).not.toContain('test-report-summary.json');
    expect(container.textContent).not.toContain('24.8 KiB');
    expect(container.querySelector('a[download]')).toBeNull();
  });

  it('renders only the artifact path and download URL returned by the server', async () => {
    await renderDetail({
      source: 'execution-kernel', runId: 'run', projectId: 'project', count: 1, verifiedCount: 0,
      completedAt: null, absentReason: null,
      artifacts: [{ path: 'actual-output.txt', byteSize: 5, checksumSha256: 'a'.repeat(64), evidenceId: null }],
    });
    await act(async () => {
      container.querySelector<HTMLButtonElement>('[data-testid="tab-artifacts"]')!.click();
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(container.textContent).toContain('actual-output.txt');
    expect(container.textContent).not.toContain('build-output-manifest.tar.gz');
    const fetchContent = vi.spyOn(globalThis, 'fetch').mockResolvedValue(new Response(JSON.stringify({
      type: 'about:blank', title: 'RES-0004', status: 404, code: 'RES-0004', category: 'RES', retryable: false,
      detail: 'Committed output file unavailable', traceId: '0'.repeat(32), causeRef: null, evidenceId: null,
    }), { status: 404, headers: { 'content-type': 'application/problem+json' } }));
    await act(async () => {
      container.querySelector<HTMLButtonElement>('[data-testid="download-artifact-actual-output.txt"]')!.click();
    });
    expect(fetchContent.mock.calls[0][0]).toBe('/v1/projects/project/runs/run/artifacts/content?path=actual-output.txt');
    expect(container.querySelector('[data-testid="artifact-download-error"]')?.textContent).toContain('HTTP 404');
    fetchContent.mockRestore();
  });
});
