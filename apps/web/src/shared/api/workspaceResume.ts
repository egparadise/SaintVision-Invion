import { apiClient } from './client';
import { refused, rememberedOperation, submitBusinessResume } from './businessResume';
import { requireOwner, sessionOwner } from './sessionOwner';
import { fetchWorkspaceStart } from './workspaceStart';
import type {
  ApprovalView,
  ControlRunView,
  WorkspaceCheckoutView,
  WorkspaceLiveCheckpoint,
  WorkspaceEnqueueResult,
  WorkspacePrepareResult,
  WorkspaceRestoreView,
  WorkspaceResumptionView,
  WorkloadSpec,
} from '../../../../../packages/contracts-ts/src';

export interface WorkspaceResumeOperation {
  /** The account that made it; nobody else repeats it. */
  owner?: string;
  projectId: string;
  runId: string;
  runVersion: number;
  sourceAttempt: number;
  stepId: string;
  nextStepId: string;
  workload: WorkloadSpec;
  restoreId: string;
  checkoutId: string;
  resumeId: string;
  prepareKey: string;
  /** A business Run is resumed through its edit lock and execution binding. */
  businessRun?: boolean;
  /** The binding of the attempt that stopped; it may still hold the edit lock. */
  previousBindingId?: string;
  /** The checkout this attempt already has, for example from the editor. */
  existingCheckout?: boolean;
  /** An edit lock this person already holds for the checkout, without a binding. */
  heldLockId?: string;
  liveCheckpoint?: WorkspaceLiveCheckpoint;
  /** The server refused it and nothing is held; the next try must be a new request. */
  abandoned?: boolean;
}

export interface PreparedResume {
  resumeId: string;
  run: ControlRunView;
  approval: ApprovalView;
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
  const { projectId, runId, sourceAttempt } = input;
  const owner = sessionOwner();
  const unfinished = rememberedOperation(input);
  if (unfinished) return unfinished;
  const source = await fetchAttemptSource(input);
  requireOwner(owner);
  // The newest output the server collected before the stop, or what the stopped attempt started from.
  const stepId = source.liveCheckpoint?.stepId ?? (sourceAttempt === 1 ? source.workload.workspaceStart?.stepId : source.workload.workspaceResume?.stepId);
  if (!stepId) throw new Error('현재 차수의 복원 단계를 확인하지 못했습니다.');
  const workload = { ...source.workload };
  delete workload.workspaceStart;
  delete workload.workspaceResume;
  const operation: WorkspaceResumeOperation = {
    ...input, owner: owner ?? undefined, stepId, nextStepId: `resume-${uuid()}`, workload,
    restoreId: uuid(), checkoutId: uuid(), resumeId: uuid(),
    prepareKey: `workspace-resume-prepare:${input.runId}:${uuid()}`,
    ...(source.liveCheckpoint && { liveCheckpoint: source.liveCheckpoint }),
  };
  // An attempt has one checkout. If the editor or an earlier try opened it, its files are the ones to continue with.
  const { checkoutId: opened, editLock } = await currentResumption(projectId, runId);
  requireOwner(owner);
  if (opened) Object.assign(operation, { checkoutId: opened, existingCheckout: true });
  if (source.businessRun) {
    Object.assign(operation, { businessRun: true, previousBindingId: 'bindingId' in source ? source.bindingId : undefined });
    if (editLock) Object.assign(operation, { checkoutId: editLock.checkoutId, existingCheckout: true, heldLockId: editLock.lockId });
  }
  return operation;
}

export async function restoreWorkspaceCheckout(operation: WorkspaceResumeOperation) {
  const base = `/v1/projects/${encodeURIComponent(operation.projectId)}/runs/${encodeURIComponent(operation.runId)}`;
  const restoreUrl = `${base}/restores/${encodeURIComponent(operation.restoreId)}`;
  requireOwner(operation.owner);
  await apiClient<WorkspaceRestoreView>(restoreUrl, {
    method: 'POST', expectedStatus: 201,
    body: JSON.stringify({
      workspaceId: operation.workload.workspaceId,
      sourceAttempt: operation.sourceAttempt,
      stepId: operation.stepId,
      expectedVersion: operation.runVersion,
    }),
  });
  requireOwner(operation.owner);
  return apiClient<WorkspaceCheckoutView>(`${restoreUrl}/checkouts/${encodeURIComponent(operation.checkoutId)}`, {
    method: 'POST', expectedStatus: 201,
    body: JSON.stringify({ expectedVersion: operation.runVersion }),
  });
}

export async function submitWorkspaceResume(operation: WorkspaceResumeOperation): Promise<PreparedResume> {
  if (operation.businessRun) return submitBusinessResume(operation, restoreWorkspaceCheckout);
  try {
    return await prepareOrdinaryResume(operation);
  } catch (error) {
    if (refused(error)) operation.abandoned = true;
    throw error;
  }
}

async function prepareOrdinaryResume(operation: WorkspaceResumeOperation): Promise<PreparedResume> {
  if (!operation.existingCheckout) await restoreWorkspaceCheckout(operation);
  requireOwner(operation.owner);
  const base = `/v1/projects/${encodeURIComponent(operation.projectId)}/runs/${encodeURIComponent(operation.runId)}`;
  const prepared = await apiClient<WorkspacePrepareResult>(`${base}/resume/prepare`, {
    method: 'POST', expectedStatus: 201, idempotencyKey: operation.prepareKey,
    body: JSON.stringify({
      checkoutId: operation.checkoutId,
      resumeId: operation.resumeId,
      stepId: operation.nextStepId,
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

export function currentResumption(projectId: string, runId: string) {
  return apiClient<{runId: string; attempt: number; version: number; sourceResumeId: string | null; preparedResumeId: string | null; checkoutId?: string | null; editLock?: {lockId: string; checkoutId: string} | null}>(
    `/v1/projects/${encodeURIComponent(projectId)}/runs/${encodeURIComponent(runId)}/resumptions/current`);
}

/** Two buttons keep a request between clicks; it still fits only while the Run has not moved on. */
export function isSameResume(
  operation: WorkspaceResumeOperation | null, input: Parameters<typeof createWorkspaceResumeOperation>[0],
): operation is WorkspaceResumeOperation {
  // What the browser kept decides for a business Run: its lock may have been released in the meantime.
  if (operation?.businessRun && operation.owner && rememberedOperation(input)?.resumeId !== operation.resumeId) return false;
  return !!operation && !operation.abandoned && operation.owner === (sessionOwner() ?? undefined) && operation.projectId === input.projectId && operation.runId === input.runId &&
    operation.runVersion === input.runVersion && operation.sourceAttempt === input.sourceAttempt;
}

/** What the current attempt was started from, with the last output collected before it stopped. */
export function fetchAttemptSource(input: Parameters<typeof createWorkspaceResumeOperation>[0]) {
  return input.sourceAttempt === 1 ? fetchWorkspaceStart(input.projectId, input.runId) : sourceResumption(input);
}

async function sourceResumption(input: Pick<WorkspaceResumeOperation, 'projectId'|'runId'|'sourceAttempt'|'runVersion'>) {
  const {projectId, runId, sourceAttempt, runVersion} = input;
  const owner = sessionOwner();
  const cursor = await currentResumption(projectId, runId);
  requireOwner(owner);
  if (cursor.runId !== runId || cursor.attempt !== sourceAttempt || cursor.version !== runVersion || !cursor.sourceResumeId) {
    throw new Error('실행 차수가 바뀌었거나 재개 기록이 없습니다. 상태를 다시 조회하세요.');
  }
  const source = await fetchWorkspaceResume(projectId, runId, cursor.sourceResumeId);
  if (source.resumeId !== cursor.sourceResumeId || source.run.runId !== runId ||
      source.workload.workspaceResume?.sourceAttempt !== sourceAttempt - 1) throw new Error('재개 기록이 현재 차수와 다릅니다.');
  return source;
}

export async function enqueueWorkspaceResume(project: string, run: string, view: WorkspaceResumptionView) {
  if (!view.approval || view.approval.status !== 'approved' || view.approval.projectId !== project ||
      view.run.runId !== run || view.approval.runId !== run) throw new Error('현재 실행의 승인이 필요합니다.');
  const result = await apiClient<WorkspaceEnqueueResult>(
    `/v1/projects/${encodeURIComponent(project)}/runs/${encodeURIComponent(run)}/resume/enqueue`, {
      method: 'POST', expectedStatus: 202, idempotencyKey: `resume-enqueue:${view.resumeId}:${view.approval.approvalId}`,
      body: JSON.stringify({resumeId:view.resumeId, approvalId:view.approval.approvalId, expectedVersion:view.run.version}),
    });
  if (!result.accepted || result.runId !== run || result.resumeId !== view.resumeId) throw new Error('재개 접수 결과가 다릅니다.');
  return result;
}
