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
const checkoutId = '123e4567-e89b-42d3-a456-426614174001';
const actualContent = 'print("actual workspace file")\n';
const existingStartView = {
  startId: 'start-existing', frozenFiles: [],
  workload: { workspaceId, workspaceResume: { checkoutId } },
  run: { runId, tenantId, projectId, state: 'failed', version: 1, attempt: 1 },
  approval: { approvalId: 'apr_existing', status: 'consumed', actionDigest: 'b'.repeat(64) },
};
const actualEditView = {
  checkoutId, revision: 1, sha256: 'c'.repeat(64),
  snapshot: {
    format: 'workspace-snapshot:1', workspaceId,
    files: [{
      path: 'actual.py', executable: false, sha256: 'd'.repeat(64),
      sizeBytes: actualContent.length, dataBase64: Buffer.from(actualContent).toString('base64'),
    }],
  },
};
const profile = {
  name: 'restricted:test:1', nodeId, imageDigests: ['sha256:' + 'a'.repeat(64)],
  commands: ['/usr/local/bin/python3'], maxCpuMillis: 4000, maxMemoryBytes: 8 * 1024 ** 3,
  maxTimeoutSeconds: 90, renewable: true, maxSnapshotBytes: 65536, maxContentBytes: 32768,
};

function button(testId: string): HTMLButtonElement {
  return document.querySelector(`[data-testid="${testId}"]`) as HTMLButtonElement;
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

  it('prepares without executing, resumes approval, and enqueues only after approval', async () => {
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
      if (url.endsWith(`/checkouts/${checkoutId}/files`)) return actualEditView as any;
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
      if (url.endsWith('/start')) return (startView || existingStartView) as any;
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
        runs={[{ id: runId, projectId, state: 'failed', attempt: 1, version: 1 } as any]}
        currentUser={{ id: 'user', name: 'Requester', role: 'requester', tenantId }}
        initialStep={3}
        initialWorkspaceId={workspaceId}
        initialRunId={runId}
      />);
      await Promise.resolve();
      await Promise.resolve();
      await Promise.resolve();
      await Promise.resolve();
    });
    await act(async () => {
      container.querySelector<HTMLButtonElement>('[data-testid="studio-stepper-step-3"]')!.click();
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(container.textContent).toContain('actual.py');
    expect(container.textContent).not.toContain('src/server.ts');
    expect(button('studio-run-prepare-button').disabled).toBe(false);
    expect(button('studio-start-approval-notice').textContent).toContain('이 값은 실행 승인이 아닙니다');
    const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')!.set!;
    const objective = document.querySelector('[data-testid="studio-run-objective-input"]') as HTMLInputElement;
    const timeout = document.querySelector('[data-testid="long-run-timeout-input"]') as HTMLInputElement;
    await act(async () => {
      setter.call(objective, 'Observed safe objective');
      objective.dispatchEvent(new Event('input', { bubbles: true }));
      objective.dispatchEvent(new Event('change', { bubbles: true }));
      setter.call(timeout, '60');
      timeout.dispatchEvent(new Event('input', { bubbles: true }));
      timeout.dispatchEvent(new Event('change', { bubbles: true }));
    });
    await act(async () => {
      button('studio-run-prepare-button').click();
      await Promise.resolve();
      await Promise.resolve();
    });

    const create = calls.find((call) => call.url.endsWith('/runs') && call.options.method === 'POST');
    const prepare = calls.find((call) => call.url.endsWith('/start/prepare'));
    expect(create?.options.body).toBe('{}');
    const prepareBody = JSON.parse(prepare?.options.body);
    expect(prepareBody).toMatchObject({
      targetNodeId: nodeId, expectedVersion: 1, objective: 'Observed safe objective',
      workload: { timeoutSeconds: 60, imageDigest: profile.imageDigests[0] },
    });
    expect(prepareBody.workload.command).toContain('actual.py');
    const sentSnapshot = Buffer.from(prepareBody.snapshotBase64, 'base64').toString('utf8');
    const sentFiles = JSON.parse(sentSnapshot).files;
    expect(sentFiles).toHaveLength(1);
    expect(sentFiles[0].path).toBe('actual.py');
    expect(Buffer.from(sentFiles[0].dataBase64, 'base64').toString('utf8')).toBe(actualContent);
    expect(sentSnapshot).not.toContain('express');
    expect(prepareBody.workload).not.toHaveProperty('objective');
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

  it('keeps the editor empty and sends no example files when no checkout is available', async () => {
    const calls: Array<{ url: string; options: any }> = [];
    vi.spyOn(client, 'apiClient').mockImplementation(async (url: string, options: any = {}) => {
      calls.push({ url, options });
      if (url.includes('/start-readiness')) return {
        projectId, workspaceId, canPrepare: true, scope: 'prepare-request-only-not-execution-approval',
        blockedBy: [], requiredApprovals: 2, objectiveRequired: true, profile,
        observedAt: '2026-12-30T00:00:00Z',
      } as any;
      if (url.includes('/execution-readiness')) return { checks: [], blockedBy: [] } as any;
      if (url.endsWith('/workspaces')) return { projectId, workspaces: [], count: 0 } as any;
      return { shards: [] } as any;
    });
    await act(async () => {
      root.render(<DeveloperStudio
        project={{ id: projectId, name: 'Empty', createdAt: '2026-12-30T00:00:00Z' }}
        nodes={[{ id: nodeId, hostname: 'node', status: 'online', observationOnly: false } as any]}
        runs={[]}
        currentUser={{ id: 'user', name: 'Requester', role: 'requester', tenantId }}
        initialStep={3}
        initialWorkspaceId={workspaceId}
      />);
      await Promise.resolve();
      await Promise.resolve();
    });
    const textarea = container.querySelector('textarea') as HTMLTextAreaElement;
    expect(textarea.value).toBe('');
    expect(textarea.disabled).toBe(true);
    expect(button('studio-run-prepare-button').disabled).toBe(true);
    expect(container.textContent).not.toContain('src/server.ts');
    expect(container.textContent).not.toContain('[CUDA]');
    button('studio-run-prepare-button').click();
    expect(calls.some((call) => call.options.method === 'POST')).toBe(false);
  });
});
