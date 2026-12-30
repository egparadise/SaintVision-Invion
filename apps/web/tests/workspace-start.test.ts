import { beforeEach, describe, expect, it, vi } from 'vitest';
import * as client from '../src/shared/api/client';
import {
  canonicalWorkspaceJson,
  createWorkspaceStartOperation,
  enqueueWorkspaceStart,
  submitWorkspaceStart,
  type WorkspaceStartRequest,
} from '../src/shared/api/workspaceStart';
import type { WorkspaceStartReadiness } from '../../../packages/contracts-ts/src';

const readiness: WorkspaceStartReadiness = {
  projectId: 'prj_0123456789ABCDEFGHJKMNPQRS', workspaceId: 'wsp_0123456789ABCDEFGHJKMNPQRS',
  canPrepare: true, scope: 'prepare-request-only-not-execution-approval', blockedBy: [],
  requiredApprovals: 2, objectiveRequired: true, observedAt: '2026-12-30T00:00:00Z',
  profile: {
    name: 'restricted:test:1', nodeId: 'nod_0123456789ABCDEFGHJKMNPQRS',
    imageDigests: ['sha256:' + 'a'.repeat(64)], commands: ['/usr/local/bin/python3'],
    maxCpuMillis: 4000, maxMemoryBytes: 8 * 1024 ** 3, maxTimeoutSeconds: 90, renewable: true,
    maxSnapshotBytes: 65536, maxContentBytes: 32768,
  },
};

function request(changes: Partial<WorkspaceStartRequest> = {}): WorkspaceStartRequest {
  return {
    readiness, tenantId: '123e4567-e89b-42d3-a456-426614174000', objective: '첫 실행을 확인합니다',
    entrypoint: 'src/main.py', files: [
      { path: 'src/nested/data.txt', content: 'data\n' },
      { path: 'src/main.py', content: 'print(1)\n' },
    ],
    cpuMillis: 1000, memoryBytes: 1024 ** 3, gpuCount: 0, timeoutSeconds: 60,
    ...changes,
  };
}

function decodedSnapshot(base64: string) {
  const bytes = Uint8Array.from(atob(base64), (character) => character.charCodeAt(0));
  return JSON.parse(new TextDecoder().decode(bytes));
}

describe('canonical first Workspace start', () => {
  beforeEach(() => vi.restoreAllMocks());

  it('uses only server profile values and a sorted bounded snapshot', async () => {
    const operation = await createWorkspaceStartOperation(request());
    expect(operation.targetNodeId).toBe(readiness.profile.nodeId);
    expect(operation.workload.imageDigest).toBe(readiness.profile.imageDigests[0]);
    expect(operation.workload.command).toEqual(['/usr/local/bin/python3', 'src/main.py']);
    expect(operation.workload.timeoutSeconds).toBe(60);
    const snapshot = decodedSnapshot(operation.snapshotBase64);
    expect(snapshot.directories).toEqual(['src', 'src/nested']);
    expect(snapshot.files.map((file: any) => file.path)).toEqual(['src/main.py', 'src/nested/data.txt']);
    expect(snapshot.files.every((file: any) => /^[0-9a-f]{64}$/.test(file.sha256))).toBe(true);
    expect(canonicalWorkspaceJson({ text: '한' })).toBe('{"text":"\\ud55c"}');
  });

  it('uses the server maximum for a blank timeout and omits an unwanted objective', async () => {
    const kernelReadiness = { ...readiness, objectiveRequired: false };
    const operation = await createWorkspaceStartOperation(request({
      readiness: kernelReadiness, objective: '서버가 원하지 않는 값', timeoutSeconds: undefined,
    }));
    expect(operation.workload.timeoutSeconds).toBe(90);
    expect(operation.objective).toBeUndefined();
  });

  it('creates an empty Run then prepares with stable retry keys and body', async () => {
    const operation = await createWorkspaceStartOperation(request());
    const run = {
      runId: 'run_0123456789ABCDEFGHJKMNPQRS', tenantId: request().tenantId,
      projectId: readiness.projectId, state: 'draft', version: 1, attempt: 0,
    };
    const prepared = {
      startId: operation.startId, workload: operation.workload,
      approval: { approvalId: 'apr_0123456789ABCDEFGHJKMNPQRS', status: 'pending' },
      run: { ...run, state: 'awaiting_approval', version: 4 },
    };
    const api = vi.spyOn(client, 'apiClient')
      .mockResolvedValueOnce(run).mockResolvedValueOnce(prepared)
      .mockResolvedValueOnce(run).mockResolvedValueOnce(prepared);
    await submitWorkspaceStart(operation);
    await submitWorkspaceStart(operation);
    expect(api.mock.calls[0][0]).toBe(`/v1/projects/${readiness.projectId}/runs`);
    expect(api.mock.calls[0][1]).toMatchObject({ method: 'POST', body: '{}', expectedStatus: 201 });
    expect(api.mock.calls[1][0]).toContain(`/runs/${run.runId}/start/prepare`);
    const firstBody = JSON.parse(String(api.mock.calls[1][1]?.body));
    expect(firstBody).toMatchObject({
      startId: operation.startId, expectedVersion: 1, targetNodeId: readiness.profile.nodeId,
      objective: '첫 실행을 확인합니다', workload: { timeoutSeconds: 60 },
    });
    expect(firstBody).not.toHaveProperty('files');
    expect(firstBody.workload).not.toHaveProperty('objective');
    expect(api.mock.calls[2][1]).toEqual(api.mock.calls[0][1]);
    expect(api.mock.calls[3][1]).toEqual(api.mock.calls[1][1]);
  });

  it('rejects requests outside the published resource and time limits', async () => {
    await expect(createWorkspaceStartOperation(request({ cpuMillis: 5000 }))).rejects.toThrow('CPU 요청');
    await expect(createWorkspaceStartOperation(request({ timeoutSeconds: 91 }))).rejects.toThrow('실행 시간');
    await expect(createWorkspaceStartOperation(request({ gpuCount: 1 }))).rejects.toThrow('GPU');
  });

  it('enqueues only an approved start with its current Run version', async () => {
    const view = {
      startId: crypto.randomUUID(), frozenFiles: [], workload: {} as any,
      run: {
        runId: 'run_0123456789ABCDEFGHJKMNPQRS', tenantId: request().tenantId,
        projectId: readiness.projectId, state: 'awaiting_approval', version: 7, attempt: 0,
      },
      approval: { approvalId: 'apr_0123456789ABCDEFGHJKMNPQRS', status: 'approved' },
    } as any;
    const api = vi.spyOn(client, 'apiClient').mockResolvedValue({ accepted: true });
    await enqueueWorkspaceStart(readiness.projectId, view.run.runId, view);
    expect(api).toHaveBeenCalledWith(expect.stringContaining('/start/enqueue'), expect.objectContaining({
      method: 'POST', expectedStatus: 202,
      body: JSON.stringify({
        startId: view.startId, approvalId: view.approval.approvalId, expectedVersion: 7,
      }),
    }));
    await expect(enqueueWorkspaceStart(readiness.projectId, view.run.runId, {
      ...view, approval: { ...view.approval, status: 'pending' },
    })).rejects.toThrow('두 사람의 승인');
  });
});
