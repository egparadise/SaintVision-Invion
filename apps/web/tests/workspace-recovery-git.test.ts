import { beforeEach, describe, expect, it, vi } from 'vitest';
import { observedNode } from '../src/shared/api/nodeObservation';
import * as client from '../src/shared/api/client';
import { createWorkspaceResumeOperation, submitWorkspaceResume } from '../src/shared/api/workspaceResume';
import {
  applyWorkspaceGit,
  proposeWorkspaceGit,
  reconcileWorkspaceGit,
  voteWorkspaceGit,
} from '../src/shared/api/workspaceGit';

const projectId = 'prj_0123456789ABCDEFGHJKMNPQRS';
const runId = 'run_0123456789ABCDEFGHJKMNPQRS';
const checkoutId = crypto.randomUUID();

describe('Workspace resume and remote Git contracts', () => {
  beforeEach(() => vi.restoreAllMocks());

  it('restores and checks out before sending a complete resume prepare body', async () => {
    const workload: any = {
      apiVersion: 'inv.saintvision.ai/v1alpha1', kind: 'Workload', workloadId: 'wld_0123456789ABCDEFGHJKMNPQRS',
      tenantId: crypto.randomUUID(), projectId, workspaceId: 'wsp_0123456789ABCDEFGHJKMNPQRS',
      resources: { cpuMillis: 1, memoryBytes: 1, gpuCount: 0, minVramBytes: 0 },
      imageDigest: 'sha256:' + 'a'.repeat(64), command: ['/probe'], timeoutSeconds: 30,
      workspaceStart: { startId: crypto.randomUUID(), stepId: 'first' },
    };
    const api = vi.spyOn(client, 'apiClient').mockImplementation(async (url: string) => {
      if (url.endsWith('/resumptions/current')) return {runId, version:8, attempt:2, sourceResumeId:'previous'} as any;
      if (url.endsWith('/resumptions/previous')) return {resumeId:'previous',run:{runId},
        workload:{...workload, workspaceResume:{stepId:'second',sourceAttempt:1}}} as any;
      if (url.includes('/restores/') && !url.includes('/checkouts/')) return { restoreId: 'restore' } as any;
      if (url.includes('/checkouts/')) return { checkoutId: 'checkout' } as any;
      if (url.endsWith('/resume/prepare')) return {
        resumeId: JSON.parse((api.mock.calls.at(-1)?.[1] as any).body).resumeId,
        run: { runId }, approval: { approvalId: 'approval' }, workload,
      } as any;
      throw new Error(`unexpected ${url}`);
    });
    const operation = await createWorkspaceResumeOperation({
      projectId, runId, runVersion: 8, sourceAttempt: 2,
    });
    expect(operation.stepId).toBe('second');
    expect(operation.nextStepId).not.toBe(operation.stepId);
    expect(operation.workload).not.toHaveProperty('workspaceStart');
    await submitWorkspaceResume(operation);
    const writes = api.mock.calls.filter(([, options]) => options?.method === 'POST');
    expect(writes.map(([url]) => url)).toEqual([
      expect.stringContaining(`/restores/${operation.restoreId}`),
      expect.stringContaining(`/restores/${operation.restoreId}/checkouts/${operation.checkoutId}`),
      expect.stringContaining('/resume/prepare'),
    ]);
    expect(JSON.parse(String(writes[0][1]?.body))).toEqual({
      workspaceId: workload.workspaceId, sourceAttempt: 2, stepId: 'second', expectedVersion: 8,
    });
    expect(JSON.parse(String(writes[1][1]?.body))).toEqual({ expectedVersion: 8 });
    expect(JSON.parse(String(writes[2][1]?.body))).toMatchObject({
      checkoutId: operation.checkoutId, resumeId: operation.resumeId,
      stepId: operation.nextStepId, expectedVersion: 8, workload: { timeoutSeconds: 30 },
    });
  });

  it('uses the remote Git proposal, votes, apply and reconcile routes instead of Run creation', async () => {
    const operation: any = {
      operationId: crypto.randomUUID(), projectId, runId, phase: 'pending', contentDigest: 'b'.repeat(64),
      requiredApprovals: 2, votes: [], proposal: { checkoutId }, snapshot: {}, result: null,
    };
    const api = vi.spyOn(client, 'apiClient').mockResolvedValue(operation);
    const input = {
      projectId, runId, checkoutId, alias: 'origin', commit: 'a'.repeat(40),
      expectedRevision: 3, expectedSha256: 'c'.repeat(64),
    };
    await proposeWorkspaceGit(input);
    expect(api.mock.calls[0][0]).toContain(`/checkouts/${checkoutId}/git`);
    expect(api.mock.calls[0][0]).not.toMatch(/\/runs$/);
    expect(JSON.parse(String(api.mock.calls[0][1]?.body))).toEqual({
      alias: 'origin', mode: 'push', commit: input.commit,
      expectedRevision: 3, expectedSha256: input.expectedSha256,
    });
    await voteWorkspaceGit(projectId, operation.operationId, operation.contentDigest, 'approve');
    expect(JSON.parse(String(api.mock.calls[1][1]?.body))).toEqual({
      contentDigest: operation.contentDigest, decision: 'approve',
    });
    await applyWorkspaceGit(projectId, operation.operationId);
    expect(api.mock.calls[2][0]).toContain('/apply');
    expect(api.mock.calls[2][1]?.body).toBe('{}');
    await reconcileWorkspaceGit(projectId, operation.operationId);
    expect(api.mock.calls[3][0]).toContain('/reconcile');
    expect(api.mock.calls[3][1]?.body).toBe('{}');
  });
});

it('keeps heartbeat authentication bound to the explicit kernel boolean', () => {
  const node = {nodeId:'node', lastHeartbeatAt:'2026-12-01T00:00:00Z'};
  for (const heartbeatAuthenticated of [undefined,null,0,1,'true',false]) {
    expect(observedNode({...node,heartbeatAuthenticated}).heartbeatAuthenticated).toBe(false);
  }
  expect(observedNode({...node,heartbeatAuthenticated:true}).heartbeatAuthenticated).toBe(true);
});
