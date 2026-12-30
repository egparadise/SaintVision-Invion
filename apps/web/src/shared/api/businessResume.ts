import { ApiError, apiClient } from './client';
import { BindingNotReleasableError } from './workspaceProblem';
import type { BusinessBindingView, BusinessEditLockView } from '../../../../../packages/contracts-ts/src';
import type { WorkspaceResumeOperation } from './workspaceResume';

const bindingUrl = (bindingId: string) => `/v1/bindings/${encodeURIComponent(bindingId)}`;
const slot = (o: Pick<WorkspaceResumeOperation, 'projectId' | 'runId' | 'runVersion' | 'sourceAttempt'>) =>
  `business-resume:${JSON.stringify([o.projectId, o.runId, o.runVersion, o.sourceAttempt])}`;

/**
 * The numbers of an unfinished request. After a lost answer or a reload the same request is sent
 * again with them; new numbers would ask the server for a second lock and a second resume.
 */
export function rememberedOperation(input: Parameters<typeof slot>[0]): WorkspaceResumeOperation | null {
  try {
    const saved = JSON.parse(sessionStorage.getItem(slot(input)) ?? 'null') as WorkspaceResumeOperation | null;
    return saved && slot(saved) === slot(input) && saved.businessRun ? saved : null;
  } catch { return null; }
}

function rememberOperation(operation: WorkspaceResumeOperation) {
  try { sessionStorage.setItem(slot(operation), JSON.stringify(operation)); } catch { /* Kept in memory by the caller. */ }
}

function forgetOperation(operation: WorkspaceResumeOperation) {
  try { sessionStorage.removeItem(slot(operation)); } catch { /* Nothing was kept. */ }
}

export async function fetchBinding(projectId: string, runId: string, bindingId: string): Promise<BusinessBindingView> {
  const view = await apiClient<BusinessBindingView>(bindingUrl(bindingId));
  if (view.bindingId !== bindingId || view.projectId !== projectId || view.runId !== runId) {
    throw new Error('업무 연결 기록이 현재 실행과 다릅니다.');
  }
  return view;
}

/** Let editing continue once the execution of this binding has stopped and settled. */
export async function releaseBinding(projectId: string, runId: string, bindingId: string): Promise<BusinessBindingView> {
  const current = await fetchBinding(projectId, runId, bindingId);
  if (current.releasedAt) return current;
  if (!current.releaseAllowed) throw new BindingNotReleasableError();
  return apiClient<BusinessBindingView>(`${bindingUrl(bindingId)}/reconcile`, {
    method: 'POST', body: '{}', idempotencyKey: `business-reconcile:${bindingId}`,
  });
}

export async function enqueueBinding(projectId: string, runId: string, bindingId: string) {
  const current = await fetchBinding(projectId, runId, bindingId);
  if (current.approval.status !== 'approved') throw new Error('두 사람의 승인이 아직 끝나지 않았습니다.');
  return apiClient(`${bindingUrl(bindingId)}/enqueue`, {
    method: 'POST', body: '{}', expectedStatus: 202, idempotencyKey: `business-enqueue:${bindingId}`,
  });
}

const refused = (error: unknown) =>
  error instanceof ApiError && error.problem.status >= 400 && error.problem.status < 500;

/** The binding was refused and its lock could not be released, so the same request must be repeated. */
class EditLockKeptError extends Error {
  constructor(readonly refusal: unknown) { super('edit lock kept'); }
}

/** Resume a business Run. A refused request is dropped; one without an answer is kept and repeated as it was. */
export async function submitBusinessResume(
  operation: WorkspaceResumeOperation, restore: (operation: WorkspaceResumeOperation) => Promise<unknown>,
): Promise<BusinessBindingView> {
  rememberOperation(operation);
  try {
    if (operation.previousBindingId) await releaseBinding(operation.projectId, operation.runId, operation.previousBindingId);
    if (!operation.existingCheckout) await restore(operation);
    return await bindBusinessResume(operation);
  } catch (error) {
    if (error instanceof EditLockKeptError) throw error.refusal;
    if (refused(error)) {
      forgetOperation(operation);
      operation.abandoned = true;
    }
    throw error;
  }
}

/** Stop editing the checkout, then freeze exactly those files for a new two-person approval. */
async function bindBusinessResume(operation: WorkspaceResumeOperation): Promise<BusinessBindingView> {
  const { projectId, runId, resumeId, checkoutId } = operation;
  const lock = await apiClient<BusinessEditLockView>(
    `/v1/workspaces/${encodeURIComponent(operation.workload.workspaceId)}/edit-lock`, {
      method: 'POST', expectedStatus: 201, idempotencyKey: `business-lock:${resumeId}`,
      body: JSON.stringify({ projectId, runId, checkoutId, expectedVersion: operation.runVersion }),
    });
  try {
    const binding = await apiClient<BusinessBindingView>(`/v1/runs/${encodeURIComponent(runId)}/bindings`, {
      method: 'POST', expectedStatus: 201, idempotencyKey: `business-bind:${resumeId}`,
      body: JSON.stringify({
        projectId, lockId: lock.lockId,
        prepare: {
          checkoutId, resumeId, stepId: operation.nextStepId, workload: operation.workload,
          expectedVersion: operation.runVersion,
        },
      }),
    });
    if (binding.resumeId !== resumeId || binding.runId !== runId || binding.lockId !== lock.lockId) {
      throw new Error('업무 연결 응답이 요청과 다릅니다. 재개 상태를 다시 확인하세요.');
    }
    forgetOperation(operation);
    return binding;
  } catch (error) {
    // Only a definite refusal proves there is no binding. After a lost answer the lock must stay.
    if (refused(error)) {
      try {
        await apiClient(`/v1/edit-locks/${encodeURIComponent(lock.lockId)}`, {
          method: 'DELETE', idempotencyKey: `business-unlock:${lock.lockId}`,
        });
      } catch { throw new EditLockKeptError(error); }
    }
    throw error;
  }
}
