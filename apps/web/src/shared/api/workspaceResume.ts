import { apiClient } from './client';
import { fetchWorkspaceStart } from './workspaceStart';
import type {
  WorkspaceCheckoutView,
  WorkspacePrepareResult,
  WorkspaceRestoreView,
  WorkspaceResumptionView,
  WorkloadSpec,
} from '../../../../../packages/contracts-ts/src';

export interface WorkspaceResumeOperation {
  projectId: string;
  runId: string;
  runVersion: number;
  sourceAttempt: number;
  stepId: string;
  workload: WorkloadSpec;
  restoreId: string;
  checkoutId: string;
  resumeId: string;
  prepareKey: string;
}

function uuid(): string {
  if (typeof crypto.randomUUID !== 'function') throw new Error('안전한 복구 요청 ID를 만들 수 없습니다.');
  return crypto.randomUUID();
}

export async function createWorkspaceResumeOperation(input: {
  projectId: string;
  runId: string;
  runVersion: number;
  sourceAttempt: number;
}): Promise<WorkspaceResumeOperation> {
  if (!Number.isSafeInteger(input.sourceAttempt) || input.sourceAttempt < 1) {
    throw new Error('복원할 실행 attempt가 없어 재개를 준비할 수 없습니다.');
  }
  const start = await fetchWorkspaceStart(input.projectId, input.runId);
  const stepId = start.workload.workspaceStart?.stepId;
  if (!stepId) throw new Error('원래 실행 Step ID를 확인하지 못해 복원 위치를 추정하지 않습니다.');
  const workload = { ...start.workload };
  delete workload.workspaceStart;
  delete workload.workspaceResume;
  return {
    ...input, stepId, workload,
    restoreId: uuid(), checkoutId: uuid(), resumeId: uuid(),
    prepareKey: `workspace-resume-prepare:${input.runId}:${uuid()}`,
  };
}

export async function submitWorkspaceResume(
  operation: WorkspaceResumeOperation,
): Promise<WorkspacePrepareResult> {
  const base = `/v1/projects/${encodeURIComponent(operation.projectId)}/runs/${encodeURIComponent(operation.runId)}`;
  const restoreUrl = `${base}/restores/${encodeURIComponent(operation.restoreId)}`;
  await apiClient<WorkspaceRestoreView>(restoreUrl, {
    method: 'POST', expectedStatus: 201,
    body: JSON.stringify({
      workspaceId: operation.workload.workspaceId,
      sourceAttempt: operation.sourceAttempt,
      stepId: operation.stepId,
      expectedVersion: operation.runVersion,
    }),
  });
  await apiClient<WorkspaceCheckoutView>(`${restoreUrl}/checkouts/${encodeURIComponent(operation.checkoutId)}`, {
    method: 'POST', expectedStatus: 201,
    body: JSON.stringify({ expectedVersion: operation.runVersion }),
  });
  const prepared = await apiClient<WorkspacePrepareResult>(`${base}/resume/prepare`, {
    method: 'POST', expectedStatus: 201, idempotencyKey: operation.prepareKey,
    body: JSON.stringify({
      checkoutId: operation.checkoutId,
      resumeId: operation.resumeId,
      stepId: operation.stepId,
      workload: operation.workload,
      expectedVersion: operation.runVersion,
    }),
  });
  if (prepared.resumeId !== operation.resumeId || prepared.run.runId !== operation.runId) {
    throw new Error('서버 재개 준비 응답의 Run 또는 resume ID가 요청과 다릅니다.');
  }
  return prepared;
}

export async function fetchWorkspaceResume(
  projectId: string,
  runId: string,
  resumeId: string,
): Promise<WorkspaceResumptionView> {
  return apiClient<WorkspaceResumptionView>(
    `/v1/projects/${encodeURIComponent(projectId)}/runs/${encodeURIComponent(runId)}/resumptions/${encodeURIComponent(resumeId)}`);
}
