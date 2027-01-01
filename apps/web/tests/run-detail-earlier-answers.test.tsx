// @vitest-environment happy-dom
import React, { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { RunDetail } from '../src/features/runs/RunDetail';
import * as client from '../src/shared/api/client';

(globalThis as any).IS_REACT_ACT_ENVIRONMENT = true;

const run = (id = 'run') => ({ id, projectId: 'project', state: 'succeeded', version: 1 }) as any;
const result = {
  source: 'execution-kernel', runId: 'run', projectId: 'project', state: 'succeeded', version: 1, attemptCount: 1,
  stateUpdatedAt: '2026-12-31T00:00:00Z', sealed: true, executionConfirmed: true, commandId: null, nodeId: null,
  stopReceipt: null, evidence: null, completedAt: null, output: null, outputAbsentReason: null,
  resourceReleasePending: false, longRun: null,
};
const answers = {
  logs: { source: 'execution-kernel', runId: 'run', completedAt: null, stdout: 'printed before', stderr: '',
    redacted: false, truncated: false, absentReason: null },
  attempts: { source: 'execution-kernel', runId: 'run', count: 1, nextCursor: null, attempts: [{ attemptNumber: 1,
    startedAt: '2026-12-31T00:00:00Z', nodeId: 'nod_1', commandId: null, stopReceiptId: null, exitCode: 0, reason: 'exited', evidenceId: null }] },
  artifacts: { source: 'execution-kernel', runId: 'run', projectId: 'project', count: 1, verifiedCount: 1,
    completedAt: null, absentReason: null, nextCursor: null, artifacts: [{ path: 'before.txt', byteSize: 1,
      checksumSha256: 'a'.repeat(64), evidenceId: null }] },
};

describe.each([
  ['logs', 'attempts', 'run-log-stdout', 'run-logs-error'],
  ['attempts', 'logs', 'run-attempt-row-1', 'run-attempts-error'],
  ['artifacts', 'logs', 'artifact-row-before.txt', 'artifacts-error'],
] as const)('the %s tab after a failed read', (tab, other, kept, error) => {
  let container: HTMLDivElement;
  let root: Root;
  let failing: boolean;

  beforeEach(async () => {
    failing = false;
    container = document.createElement('div');
    document.body.appendChild(container);
    root = createRoot(container);
    vi.spyOn(client, 'apiClient').mockImplementation(async (url: string) => {
      if (url.endsWith('/result')) return result as any;
      if (url.endsWith(`/${tab}`) && failing) throw new Error('Failed to fetch');
      if (url.endsWith('/logs')) return answers.logs as any;
      if (url.endsWith('/attempts')) return answers.attempts as any;
      if (url.endsWith('/artifacts')) return answers.artifacts as any;
      return { shards: [] } as any;
    });
    await act(async () => { root.render(<RunDetail run={run()} onBack={() => undefined} />); });
  });
  afterEach(() => {
    act(() => root.unmount());
    container.remove();
    vi.restoreAllMocks();
  });

  const byId = (id: string) => container.querySelector<HTMLElement>(`[data-testid="${id}"]`);
  const open = (name: string) => act(async () => { byId(`tab-${name}`)!.click(); });

  it('says that what stays is an earlier answer and when it was read', async () => {
    await open(tab);
    expect(byId(kept)).not.toBeNull();
    expect(byId(`run-${tab}-earlier`)).toBeNull();
    await open(other);
    failing = true;
    await open(tab);
    expect(byId(error)!.textContent).toContain('조회 실패');
    expect(byId(kept)).not.toBeNull();
    expect(byId(`run-${tab}-earlier`)?.textContent).toMatch(/이전에 읽은 값이며 지금 값과 다를 수 있습니다\. 읽은 시각: \d{4}\./);
    expect(byId(`run-${tab}-earlier`)!.getAttribute('role')).toBe('status');
    // The next good read is the current answer again.
    failing = false;
    await open(other);
    await open(tab);
    expect(byId(`run-${tab}-earlier`)).toBeNull();
    expect(byId(error)).toBeNull();
  });

  it('shows no earlier answer when nothing was read before, or only for another Run', async () => {
    failing = true;
    await open(tab);
    expect(byId(error)).not.toBeNull();
    expect(byId(`run-${tab}-earlier`)).toBeNull();
    failing = false;
    await open(other);
    await open(tab);
    failing = true;
    await act(async () => { root.render(<RunDetail run={run('other')} onBack={() => undefined} />); });
    expect(byId(error)).not.toBeNull();
    expect(byId(kept)).toBeNull();
    expect(byId(`run-${tab}-earlier`)).toBeNull();
  });
});
