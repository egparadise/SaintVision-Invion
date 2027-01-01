import { useSyncExternalStore } from 'react';
import type { ApprovalMode, ApprovalModeView } from '../../../../../packages/contracts-ts/src';
import { apiClient } from './client';

export const APPROVAL_MODE_URL = '/v1/operations/approval-mode';

/** Only for sentences that come before any request exists. Each request carries its own mode, and that one decides. */
let mode: ApprovalMode | null = null;
const listeners = new Set<() => void>();

export function noteApprovalMode(next: ApprovalMode | null): void {
  if (next === mode) return;
  mode = next;
  listeners.forEach((notify) => notify());
}
// The next account may belong to another organisation.
(globalThis.__sv_auth_teardown_listeners ??= new Set()).add(() => noteApprovalMode(null));

export async function fetchApprovalMode(options?: { signal?: AbortSignal }): Promise<ApprovalModeView> {
  const view = await apiClient<ApprovalModeView>(APPROVAL_MODE_URL, { ...options, expectedStatus: 200 });
  const version = view?.approvalModeVersion;
  if (!['independent-two', 'single-operator'].includes(view?.approvalMode) || !Number.isSafeInteger(version) ||
      version < (view.approvalMode === 'single-operator' ? 1 : 0) ||
      !(view.changedAt === null || Number.isFinite(Date.parse(view.changedAt)))) {
    throw new Error('승인 방식 응답이 약속한 형식과 다릅니다.');
  }
  noteApprovalMode(view.approvalMode);
  return view;
}

const subscribe = (listener: () => void) => { listeners.add(listener); return () => { listeners.delete(listener); }; };
const isSingle = () => mode === 'single-operator';

export const useApprovalMode = (): ApprovalMode | null => useSyncExternalStore(subscribe, () => mode, () => mode);
export const useSingleOperatorMode = (): boolean => useSyncExternalStore(subscribe, isSingle, isSingle);
export const singleOperatorMode = isSingle;
