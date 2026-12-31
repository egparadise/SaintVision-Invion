/** @vitest-environment happy-dom */
import React, { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { DeveloperStudio } from '../src/features/studio/DeveloperStudio';
import * as client from '../src/shared/api/client';

(globalThis as any).IS_REACT_ACT_ENVIRONMENT = true;

const projectId = 'prj_0123456789ABCDEFGHJKMNPQRS';
const workspaceId = 'wsp_0123456789ABCDEFGHJKMNPQRS';
const runId = 'run_0123456789ABCDEFGHJKMNPQRS';
const nodeId = 'nod_0123456789ABCDEFGHJKMNPQRS';
const tenantId = '123e4567-e89b-42d3-a456-426614174000';
const profile = {
  name: 'restricted:test:1', nodeId, imageDigests: ['sha256:' + 'a'.repeat(64)],
  commands: ['/usr/local/bin/python3'], maxCpuMillis: 4000, maxMemoryBytes: 8 * 1024 ** 3,
  maxTimeoutSeconds: 90, renewable: true, maxSnapshotBytes: 65536, maxContentBytes: 32768,
};

function button(testId: string): HTMLButtonElement {
  return document.querySelector(`[data-testid="${testId}"]`) as HTMLButtonElement;
}

async function provideWork() {
  const type = (selector: string, value: string) => act(async () => {
    const element = document.querySelector(selector) as HTMLInputElement;
    Object.getOwnPropertyDescriptor(Object.getPrototypeOf(element), 'value')!.set!.call(element, value);
    element.dispatchEvent(new Event('input', { bubbles: true }));
  });
  await type('[data-testid="studio-new-file-path"]', 'main.py');
  await act(async () => { (document.querySelector('[data-testid="studio-new-file"]') as HTMLButtonElement).click(); });
  await type('textarea', 'print(1)\n');
  if (!(document.querySelector('[data-testid="studio-run-objective-input"]') as HTMLInputElement).disabled) {
    await type('[data-testid="studio-run-objective-input"]', '입력 확인');
  }
}

describe('DeveloperStudio actual start API sequence', () => {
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

  it.each([
    ['', null], [' after an earlier Run was opened in Studio', 'run_OLD'],
  ])('prepares without executing, resumes approval, and enqueues only after approval%s', async (_name, opened) => {
    const earlier = { id: 'run_OLD', projectId, state: 'cancelled', version: 7, attempt: 1 } as any;
    const run = { runId, tenantId, projectId, state: 'draft', version: 1, attempt: 0 };
    const approval = {
      approvalId: 'apr_0123456789ABCDEFGHJKMNPQRS', status: 'pending', actionDigest: 'a'.repeat(64),
    };
    let prepared: any;
    let startView: any;
    let currentRun: any = run;
    const calls: Array<{ url: string; options: any }> = [];
    vi.spyOn(client, 'apiClient').mockImplementation(async (url: string, options: any = {}) => {
      calls.push({ url, options });
      if (url.includes('/start-readiness')) return {
        projectId, workspaceId, canPrepare: true, scope: 'prepare-request-only-not-execution-approval',
        blockedBy: [], requiredApprovals: 2, objectiveRequired: true, profile,
        observedAt: '2026-12-30T00:00:00Z',
      } as any;
      if (url.includes('/execution-readiness')) return {
        projectId, workspaceId, executable: false, scope: 'workspace-preconditions-not-execution-admission',
        nodeReadiness: 'unknown', admissionRequired: true, checks: [], blockedBy: [], summary: 'prepare only',
      } as any;
      if (url.endsWith('/workspaces')) return { projectId, workspaces: [], count: 0 } as any;
      if (url.endsWith('/runs') && options.method === 'POST') return run as any;
      if (url.endsWith('/start/prepare')) {
        const body = JSON.parse(options.body);
        currentRun = { ...run, state: 'awaiting_approval', version: 4 };
        prepared = {
          startId: body.startId, workload: body.workload, approval, run: currentRun,
        };
        startView = { ...prepared, frozenFiles: [] };
        return prepared;
      }
      if (url.endsWith('/start')) return startView;
      if (url.endsWith('/start/enqueue')) {
        currentRun = { ...currentRun, state: 'scheduled', version: 5 };
        return { startId: startView.startId, runId, commandId: crypto.randomUUID(), accepted: true } as any;
      }
      if (url.endsWith(`/runs/${runId}`)) return currentRun;
      if (url.endsWith('/result')) return {};
      return { shards: [] } as any;
    });

    await act(async () => {
      root.render(<DeveloperStudio
        project={{ id: projectId, name: 'Start', createdAt: '2026-12-30T00:00:00Z' }}
        nodes={[{ id: nodeId, hostname: 'node', status: 'online', observationOnly: false } as any]}
        runs={opened ? [earlier] : []}
        currentUser={{ id: 'user', name: 'Requester', role: 'requester', tenantId }}
        initialStep={3}
        initialWorkspaceId={workspaceId}
        initialRunId={opened}
      />);
      await Promise.resolve();
      await Promise.resolve();
    });
    if (opened) await act(async () => { button('studio-stepper-step-3').click(); });
    expect(button('studio-run-prepare-button').disabled).toBe(true);
    await provideWork();
    expect(button('studio-run-prepare-button').disabled).toBe(false);
    expect(button('studio-start-approval-notice').textContent).toContain('이 값은 실행 승인이 아닙니다');
    const timeout = document.querySelector('[data-testid="long-run-timeout-input"]') as HTMLInputElement;
    await act(async () => {
      const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')!.set!;
      setter.call(timeout, '60');
      timeout.dispatchEvent(new Event('input', { bubbles: true }));
      timeout.dispatchEvent(new Event('change', { bubbles: true }));
    });
    await act(async () => {
      button('studio-run-prepare-button').click();
      await vi.waitFor(() => expect(calls.some((call) => call.url.endsWith('/start/prepare'))).toBe(true));
      await Promise.resolve();
      await Promise.resolve();
    });

    const create = calls.find((call) => call.url.endsWith('/runs') && call.options.method === 'POST');
    const prepare = calls.find((call) => call.url.endsWith('/start/prepare'));
    expect(create?.options.body).toBe('{}');
    const prepareBody = JSON.parse(prepare?.options.body);
    expect(prepareBody).toMatchObject({
      targetNodeId: nodeId, expectedVersion: 1, objective: '입력 확인',
      workload: { timeoutSeconds: 60, imageDigest: profile.imageDigests[0] },
    });
    expect(prepareBody.workload).not.toHaveProperty('objective');
    expect(container.textContent).toContain(`실행 세션: ${runId}`);
    expect(button('studio-start-approval-status').textContent).toContain('pending');
    expect(document.querySelector('[data-testid="studio-start-enqueue-button"]')).toBeNull();
    expect(calls.some((call) => call.url.endsWith('/start/enqueue'))).toBe(false);

    startView = { ...startView, approval: { ...approval, status: 'approved' } };
    await act(async () => {
      button('studio-start-approval-refresh').click();
      await Promise.resolve();
    });
    expect(button('studio-start-approval-status').textContent).toContain('approved');
    await act(async () => {
      button('studio-start-enqueue-button').click();
      await Promise.resolve();
      await Promise.resolve();
    });
    const enqueue = calls.find((call) => call.url.endsWith('/start/enqueue'));
    expect(JSON.parse(enqueue?.options.body)).toEqual({
      startId: startView.startId, approvalId: approval.approvalId, expectedVersion: 4,
    });
    expect(container.textContent).toContain('서버가 시작 요청을 접수했습니다');
    expect(container.textContent).toContain('장비 시작과 종료는 실행 결과로 확인합니다');
  });

  async function open(readiness: Record<string, unknown>, extra: (url: string) => unknown = () => undefined, props = {}) {
    vi.spyOn(client, 'apiClient').mockImplementation(async (url: string) => {
      const answer = extra(url);
      if (answer !== undefined) return answer as any;
      if (url.includes('/start-readiness')) return {
        projectId, workspaceId, canPrepare: true, scope: 'prepare-request-only-not-execution-approval',
        blockedBy: [], requiredApprovals: 2, objectiveRequired: true,
        profile: { ...profile, maxTimeoutSeconds: 15, renewable: false },
        observedAt: '2026-12-30T00:00:00Z', ...readiness,
      } as any;
      if (url.endsWith('/workspaces')) return { projectId, workspaces: [], count: 0 } as any;
      if (url.includes('/execution-readiness')) return { checks: [], blockedBy: [] } as any;
      return { shards: [] } as any;
    });
    await act(async () => {
      root.render(<DeveloperStudio
        project={{ id: projectId, name: 'Start', createdAt: '2026-12-30T00:00:00Z' }}
        nodes={[{ id: nodeId, hostname: 'node', status: 'online', observationOnly: false } as any]}
        runs={[]} currentUser={{ id: 'user', name: 'Requester', role: 'requester', tenantId }}
        initialStep={3} initialWorkspaceId={workspaceId} {...props}
      />);
      await Promise.resolve();
      await Promise.resolve();
    });
  }

  it('shows the real maximum of a short profile and does not prepare a longer run', async () => {
    await open({});
    await provideWork();
    expect(button('run-time-limit').textContent).toContain('15초');
    expect(button('run-time-limit').textContent).toContain('긴 작업을 할 수 없는 설정');
    const type = (value: string) => act(async () => {
      const input = document.querySelector('[data-testid="long-run-timeout-input"]') as HTMLInputElement;
      Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')!.set!.call(input, value);
      input.dispatchEvent(new Event('input', { bubbles: true }));
    });
    await type('16');
    expect(button('studio-run-prepare-button').disabled).toBe(true);
    await type('15');
    expect(button('studio-run-prepare-button').disabled).toBe(false);
  });

  it('explains every reason and keeps the name of one it does not know', async () => {
    await open({ canPrepare: false, blockedBy: ['short_profile_timeout_exceeded', 'something_new'] });
    const text = button('studio-start-readiness-blocked').textContent!;
    expect(text).toContain('짧은 작업에 허용된 최대 시간보다 깁니다');
    expect(text).toContain('(short_profile_timeout_exceeded)');
    expect(text).toContain('이 화면이 설명하지 못합니다');
    expect(text).toContain('(something_new)');
    expect(button('studio-run-prepare-button').disabled).toBe(true);
  });

  it('says that the time limit ended the run', async () => {
    await open({}, (url) => {
      if (url.endsWith('/result')) return {
        runId, state: 'failed', output: null, evidence: { result: 'failed', action: 'execute' },
        stopReceipt: { receiptId: 'r', processStarted: true, exitCode: 137, reason: 'timeout', finishedAt: '2026-12-30T00:00:15Z' },
      };
      if (url.endsWith(`/runs/${runId}`)) return { runId, tenantId, projectId, state: 'failed', version: 6, attempt: 1 };
      return undefined;
    }, { initialStep: 4, initialRunId: runId });
    expect(button('studio-time-limit-notice').textContent).toContain('실패 이유: 시간 제한');
  });
});
