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
    vi.useRealTimers();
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

  it('tells before the start that long runs are not possible, and refuses a longer time at once', () => {
    const show = (value: string) => act(() => {
      root.render(<LongRunTimeoutField id="timeout" value={value} onChange={() => undefined}
        limits={{ maxTimeoutSeconds: 15, renewable: false }} />);
    });
    show('');
    expect(container.querySelector('[data-testid="run-time-limit"]')?.textContent).toContain('최대 실행 시간은 15초');
    expect(container.querySelector('[data-testid="run-time-limit"]')?.textContent).toContain('긴 작업을 할 수 없는 설정');
    expect(container.querySelector('[data-testid="long-run-timeout-error"]')).toBeNull();
    show('15');
    expect(container.querySelector('[data-testid="long-run-timeout-error"]')).toBeNull();
    show('16');
    const error = container.querySelector('[data-testid="long-run-timeout-error"]')!;
    expect(error.textContent).toContain('최대 15초까지만');
    expect(container.querySelector('input')!.getAttribute('aria-invalid')).toBe('true');
    expect(container.querySelector('input')!.getAttribute('aria-describedby')).toContain(error.id);
  });

  it.each([['timeout', true], ['exited', false]])('names the time limit for a short run stopped by %s', async (reason, shown) => {
    vi.spyOn(client, 'apiClient').mockImplementation(async (url: string) => (url.endsWith('/result') ? {
      ...result, longRun: undefined, evidence: { result: 'failed', action: 'execute' },
      stopReceipt: { receiptId: 'r', processStarted: true, exitCode: 137, reason, finishedAt: '2026-01-01T00:00:15Z' },
    } : { shards: [] }) as any);
    await act(async () => {
      root.render(<RunDetail run={{ id: 'run', projectId: 'project', state: 'failed', attempt: 1, version: 1 }} onBack={() => undefined} />);
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(Boolean(container.querySelector('[data-testid="run-time-limit-notice"]'))).toBe(shown);
    await act(async () => {
      root.render(<EvidenceViewer runId="run" projectId="project" onBack={() => undefined} />);
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(container.querySelector('[data-testid="evidence-run-failed-notice"]')!.textContent?.includes('시간 제한')).toBe(shown);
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

  it('stops result polling on 401 and asks the user to log in again', async () => {
    vi.useFakeTimers();
    let resultRequests = 0;
    vi.spyOn(client, 'apiClient').mockImplementation(async (url: string) => {
      if (url.endsWith('/result')) {
        resultRequests += 1;
        throw new client.ApiError({ status: 401, title: 'unauthorized', detail: 'expired' } as any);
      }
      return { shards: [] } as any;
    });
    await act(async () => {
      root.render(<RunDetail
        run={{ id: 'run', projectId: 'project', state: 'running', attempt: 1, version: 1 }}
        onBack={() => undefined}
      />);
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(container.querySelector('[data-testid="run-result-error"]')?.textContent).toContain('다시 로그인');
    await act(async () => { await vi.advanceTimersByTimeAsync(60_000); });
    expect(resultRequests).toBe(1);
  });

  it('labels a cached result as stale and backs off after a 503', async () => {
    vi.useFakeTimers();
    let resultRequests = 0;
    vi.spyOn(client, 'apiClient').mockImplementation(async (url: string) => {
      if (url.endsWith('/result')) {
        resultRequests += 1;
        if (resultRequests === 2) {
          throw new client.ApiError({ status: 503, title: 'unavailable', detail: 'try again' } as any);
        }
        return {
          ...result, state: 'running', longRun: {
            ...result.longRun, connectionState: 'connected', stopCause: null,
          },
        } as any;
      }
      return { shards: [] } as any;
    });
    await act(async () => {
      root.render(<RunDetail
        run={{ id: 'run', projectId: 'project', state: 'running', attempt: 1, version: 1 }}
        onBack={() => undefined}
      />);
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(container.querySelector('[data-testid="long-run-status-panel"]')).not.toBeNull();
    await act(async () => { await vi.advanceTimersByTimeAsync(2000); });
    expect(resultRequests).toBe(2);
    expect(container.querySelector('[data-testid="run-result-error"]')?.textContent).toContain('마지막으로 읽은 값이며 지금은 확인하지 못했습니다');
    expect(container.querySelector('[data-testid="long-run-status-panel"]')).not.toBeNull();
    await act(async () => { await vi.advanceTimersByTimeAsync(3999); });
    expect(resultRequests).toBe(2);
    await act(async () => { await vi.advanceTimersByTimeAsync(1); });
    expect(resultRequests).toBe(3);
  });

  it('ignores a late cancellation response after the selected Run changes', async () => {
    let finishCancel!: () => void;
    const pendingCancel = new Promise<void>((resolve) => { finishCancel = resolve; });
    vi.spyOn(client, 'apiClient').mockImplementation(async (url: string) => {
      if (url.endsWith('/result')) return {
        ...result, state: 'running', longRun: {
          ...result.longRun, connectionState: 'connected', stopCause: null,
        },
      } as any;
      return { shards: [] } as any;
    });
    const onCancelRun = vi.fn().mockReturnValue(pendingCancel);
    await act(async () => {
      root.render(<RunDetail
        run={{ id: 'run-a', projectId: 'project', state: 'running', attempt: 1, version: 1 }}
        onBack={() => undefined}
        onCancelRun={onCancelRun}
      />);
      await Promise.resolve();
      await Promise.resolve();
    });
    const openCancel = Array.from(container.querySelectorAll('button')).find(
      (button) => button.textContent?.includes('⛔ Run 취소 (S04)'),
    )!;
    await act(async () => { openCancel.click(); });
    const confirm = Array.from(container.querySelectorAll('button')).find(
      (button) => button.textContent?.includes('즉시 취소 실행'),
    )!;
    await act(async () => { confirm.click(); });
    expect(onCancelRun).toHaveBeenCalledWith('run-a');
    await act(async () => {
      root.render(<RunDetail
        run={{ id: 'run-b', projectId: 'project', state: 'running', attempt: 1, version: 1 }}
        onBack={() => undefined}
        onCancelRun={vi.fn().mockResolvedValue(undefined)}
      />);
      await Promise.resolve();
    });
    await act(async () => { finishCancel(); await pendingCancel; });
    expect(container.textContent).not.toContain('취소 요청이 전달되었습니다');
    expect(container.querySelector('[data-testid="long-run-stop-notice"]')).toBeNull();
  });
});
