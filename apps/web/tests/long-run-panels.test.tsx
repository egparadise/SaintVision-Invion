/** @vitest-environment happy-dom */
import React, { act } from 'react';
import { createRoot, Root } from 'react-dom/client';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { LongRunStatusPanel } from '../src/features/runs/LongRunStatusPanel';
import { LongRunTimeoutField } from '../src/features/studio/LongRunTimeoutField';
import { LongRunGatePanel } from '../src/features/admin/LongRunGatePanel';
import { EvidenceViewer } from '../src/features/evidence/EvidenceViewer';
import { RunDetail } from '../src/features/runs/RunDetail';
import * as client from '../src/shared/api/client';
import type { RunResultView } from '../src/contracts/types';

(globalThis as any).IS_REACT_ACT_ENVIRONMENT = true;

const result = {
  source: 'execution-kernel', runId: 'run', projectId: 'project', state: 'failed', version: 1,
  attemptCount: 1, stateUpdatedAt: '2026-01-01T00:00:00Z', sealed: false, executionConfirmed: false,
  commandId: 'command', nodeId: 'node', stopReceipt: null, evidence: null, completedAt: null,
  output: null, outputAbsentReason: null, resourceReleasePending: false,
  longRun: {
    instanceId: 'instance', connectionState: 'ended', lastConfirmedAt: null,
    observedAt: '2026-01-01T00:00:00Z', totalNotAfter: '2026-01-01T00:10:00Z', stopCause: 'unknown',
  },
} as unknown as RunResultView;

describe('long run accessible panels', () => {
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

  it('labels progress fields and keeps unknown termination as an alert', () => {
    act(() => { root.render(<LongRunStatusPanel result={result} />); });
    expect(container.querySelector('section')?.getAttribute('aria-labelledby')).toBe('long-run-status-title');
    expect(container.querySelector('[data-testid="long-run-last-confirmed"]')?.textContent).toBe('미확인');
    expect(container.querySelector('[data-testid="long-run-remaining"]')?.textContent).toBe('10분 0초');
    expect(container.querySelector('[data-testid="long-run-stop-notice"]')?.getAttribute('role')).toBe('alert');
    expect(container.textContent).toContain('성공이나 취소로 판단하지 마세요');
  });

  it('associates the timeout input with help and disables it without server limits', () => {
    act(() => {
      root.render(<LongRunTimeoutField id="timeout" value="" onChange={() => undefined} />);
    });
    const input = container.querySelector('input')!;
    expect(input.disabled).toBe(true);
    expect(input.getAttribute('aria-describedby')).toBe('timeout-help');
    expect(container.querySelector('[role="status"]')?.textContent).toContain('최대 실행 시간 한도');
  });

  it('shows the server-approved maximum without inventing a default', () => {
    act(() => {
      root.render(<LongRunTimeoutField id="timeout" value="" onChange={() => undefined}
        limits={{ maxTimeoutSeconds: 600, renewable: true }} />);
    });
    expect(container.querySelector('input')!.max).toBe('600');
    expect(container.textContent).toContain('서버가 공개한 승인 시간 600초');
    expect(container.textContent).not.toContain('서버 기본값');
  });

  it('shows actual gate counts and closed state', async () => {
    vi.spyOn(client, 'apiClient').mockResolvedValue({
      closed: true, version: 2, confirmed: 3, active: 3, lostContact: 1,
      latestTotalNotAfter: null, nodes: [{ nodeId: 'node', active: 3 }], observedAt: '2026-01-01T00:00:00Z',
    });
    await act(async () => { root.render(<LongRunGatePanel />); });
    await act(async () => { container.querySelector('button')!.click(); await Promise.resolve(); });
    expect(container.textContent).toContain('실행 중인 긴 작업: 3건');
    expect(container.textContent).toContain('차단됨');
    expect(container.textContent).not.toContain('재배포를 보류하세요');
  });

  it('fails closed when the gate API is unavailable', async () => {
    vi.spyOn(client, 'apiClient').mockRejectedValue(new Error('missing'));
    await act(async () => { root.render(<LongRunGatePanel />); });
    await act(async () => { container.querySelector('button')!.click(); await Promise.resolve(); });
    expect(container.querySelector('[role="alert"]')?.textContent).toContain('재배포를 보류하세요');
    expect(container.textContent).not.toContain('실행 중인 긴 작업: 0건');
  });

  it('shows unknown long-run termination in EvidenceViewer without promoting it', async () => {
    vi.spyOn(client, 'apiClient').mockResolvedValue(result);
    await act(async () => {
      root.render(<EvidenceViewer runId="run" projectId="project" onBack={() => undefined} />);
      await Promise.resolve();
    });
    expect(container.querySelector('[data-testid="evidence-long-run-notice"]')?.getAttribute('role')).toBe('alert');
    expect(container.textContent).toContain('원인을 확인할 수 없습니다');
    expect(container.textContent).toContain('성공이나 취소로 판단하지 마세요');
  });

  it.each([403, 503])('uses execution-limits HTTP %s without inventing request permission', async (status) => {
    vi.spyOn(client, 'apiClient').mockImplementation(async (url: string) => {
      if (url.endsWith('/execution-limits')) {
        throw new client.ApiError({ status, title: 'limits', detail: 'limits unavailable' } as any);
      }
      if (url.endsWith('/result')) return {
        ...result, state: 'running', longRun: {
          ...result.longRun, connectionState: 'connected', stopCause: null,
        },
      } as any;
      return { shards: [] } as any;
    });
    await act(async () => {
      root.render(<RunDetail
        run={{ id: 'run', projectId: 'project', state: 'running', attempt: 1, version: 1 }}
        onBack={() => undefined}
        onCancelRun={vi.fn().mockResolvedValue(undefined)}
      />);
      await Promise.resolve();
      await Promise.resolve();
    });
    const cancel = Array.from(container.querySelectorAll('button')).find(
      (button) => button.textContent?.includes('⛔ Run 취소 (S04)'),
    );
    expect(Boolean(cancel)).toBe(status === 503);
  });
});
