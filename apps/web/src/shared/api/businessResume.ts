import { singleOperatorFacts } from './singleOperator';
import { ApiError, apiClient } from './client';
import { requireOwner, sessionOwner } from './sessionOwner';
import { BindingNotReleasableError } from './workspaceProblem';
import type { BusinessBindingView, BusinessEditLockView } from '../../../../../packages/contracts-ts/src';
import type { WorkspaceResumeOperation } from './workspaceResume';

const bindingUrl = (bindingId: string) => `/v1/bindings/${encodeURIComponent(bindingId)}`;
type Resume = Pick<WorkspaceResumeOperation, 'projectId' | 'runId' | 'runVersion' | 'sourceAttempt'>;
/** One slot for each account: another person in this tab neither reads nor removes it. */
const slot = (owner: string, o: Resume) =>
  `business-resume:${JSON.stringify([owner, o.projectId, o.runId, o.runVersion, o.sourceAttempt])}`;

/**
 * The numbers of an unfinished request. After a lost answer or a reload the same request is sent
 * again with them; new numbers would ask the server for a second lock and a second resume.
 * They stay until the same account logs in again.
 */
export function rememberedOperation(input: Resume): WorkspaceResumeOperation | null {
  const owner = sessionOwner();
  if (!owner) return null;
  try {
    const saved = JSON.parse(sessionStorage.getItem(slot(owner, input)) ?? 'null') as WorkspaceResumeOperation | null;
    return saved && saved.owner === owner && slot(owner, saved) === slot(owner, input) && saved.businessRun ? saved : null;
  } catch { return null; }
}

function rememberOperation(operation: WorkspaceResumeOperation) {
  if (!operation.owner) return;
  try { sessionStorage.setItem(slot(operation.owner, operation), JSON.stringify(operation)); } catch { /* Kept in memory by the caller. */ }
}

/** Removes this request of the account that made it, never a later one in the same place. */
function forgetOperation(operation: WorkspaceResumeOperation | null) {
  if (!operation?.owner) return;
  try {
    const key = slot(operation.owner, operation);
    if (JSON.parse(sessionStorage.getItem(key) ?? 'null')?.resumeId === operation.resumeId) sessionStorage.removeItem(key);
  } catch { /* Nothing was kept. */ }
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
  const owner = sessionOwner();
  const current = await fetchBinding(projectId, runId, bindingId);
  requireOwner(owner);
  if (current.releasedAt) return current;
  if (!current.releaseAllowed) throw new BindingNotReleasableError();
  return apiClient<BusinessBindingView>(`${bindingUrl(bindingId)}/reconcile`, {
    method: 'POST', body: '{}', idempotencyKey: `business-reconcile:${bindingId}`,
  });
}

export async function enqueueBinding(projectId: string, runId: string, bindingId: string) {
  const owner = sessionOwner();
  const current = await fetchBinding(projectId, runId, bindingId);
  requireOwner(owner);
  if (current.approval.status !== 'approved') throw new Error(`${singleOperatorFacts(current.approval) ? '운영자의' : '두 사람의'} 승인이 아직 끝나지 않았습니다.`);
  return apiClient(`${bindingUrl(bindingId)}/enqueue`, {
    method: 'POST', body: '{}', expectedStatus: 202, idempotencyKey: `business-enqueue:${bindingId}`,
  });
}

/** An ended login (401) decides nothing about the request, so it is kept for the next login. */
export const refused = (error: unknown) =>
  error instanceof ApiError && error.problem.status >= 400 && error.problem.status < 500 && error.problem.status !== 401;

/** The binding was refused and its lock could not be released, so the same request must be repeated. */
class EditLockKeptError extends Error {
  constructor(readonly refusal: unknown) { super('edit lock kept'); }
}

/** Resume a business Run. A refused request is dropped; one without an answer is kept and repeated as it was. */
export async function submitBusinessResume(
  operation: WorkspaceResumeOperation, restore: (operation: WorkspaceResumeOperation) => Promise<unknown>,
): Promise<BusinessBindingView> {
  requireOwner(operation.owner);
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

/** Let editing continue after a preparation that stopped between its lock and its binding. */
export async function releaseUnboundLock(lockId: string, unfinished: Resume): Promise<void> {
  // Which request named this lock is settled before waiting: afterwards another account may be here.
  const named = rememberedOperation(unfinished);
  await apiClient(`/v1/edit-locks/${encodeURIComponent(lockId)}`, {
    method: 'DELETE', idempotencyKey: `business-unlock:${lockId}`,
  });
  forgetOperation(named); // The next preparation takes a new lock.
}

/** Stop editing the checkout, then freeze exactly those files for a new two-person approval. */
async function bindBusinessResume(operation: WorkspaceResumeOperation): Promise<BusinessBindingView> {
  const { projectId, runId, resumeId, checkoutId } = operation;
  requireOwner(operation.owner);
  // The holder may have lost the first request with its browser session; the lock itself is still theirs.
  const lockId = operation.heldLockId ?? (await apiClient<BusinessEditLockView>(
    `/v1/workspaces/${encodeURIComponent(operation.workload.workspaceId)}/edit-lock`, {
      method: 'POST', expectedStatus: 201, idempotencyKey: `business-lock:${resumeId}`,
      body: JSON.stringify({ projectId, runId, checkoutId, expectedVersion: operation.runVersion }),
    })).lockId;
  requireOwner(operation.owner);
  try {
    const binding = await apiClient<BusinessBindingView>(`/v1/runs/${encodeURIComponent(runId)}/bindings`, {
      method: 'POST', expectedStatus: 201, idempotencyKey: `business-bind:${resumeId}`,
      body: JSON.stringify({
        projectId, lockId,
        prepare: {
          checkoutId, resumeId, stepId: operation.nextStepId, workload: operation.workload,
          expectedVersion: operation.runVersion,
        },
      }),
    });
    if (binding.resumeId !== resumeId || binding.runId !== runId || binding.lockId !== lockId) {
      throw new Error('업무 연결 응답이 요청과 다릅니다. 재개 상태를 다시 확인하세요.');
    }
    forgetOperation(operation);
    return binding;
  } catch (error) {
    // Only a definite refusal proves there is no binding. After a lost answer the lock must stay.
    if (refused(error)) {
      try {
        requireOwner(operation.owner);
        await releaseUnboundLock(lockId, operation);
      } catch { throw new EditLockKeptError(error); }
    }
    throw error;
  }
}
