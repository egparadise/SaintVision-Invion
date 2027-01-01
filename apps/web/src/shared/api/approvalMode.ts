import { useSyncExternalStore } from 'react';
import type { ApprovalMode, ApprovalModeView } from '../../../../../packages/contracts-ts/src';
import { ApiError, apiClient } from './client';
import { problemText } from './problemText';

/** Only for sentences that come before any request exists. Each request carries its own mode, and that one decides. */
let mode: ApprovalMode | null = null;
const listeners = new Set<() => void>();

export function noteApprovalMode(next: ApprovalMode | null): void {
  if (next === mode) return;
  mode = next;
  listeners.forEach((notify) => notify());
}
export async function fetchApprovalMode(options?: { signal?: AbortSignal }): Promise<ApprovalModeView> {
  const view = await apiClient<ApprovalModeView>('/v1/operations/approval-mode', { ...options, method: 'GET', expectedStatus: 200 });
  const version = view?.approvalModeVersion;
  if (!['independent-two', 'single-operator'].includes(view?.approvalMode) || !Number.isSafeInteger(version) ||
      version < (view.approvalMode === 'single-operator' ? 1 : 0) ||
      !(view.changedAt === null || Number.isFinite(Date.parse(view.changedAt)))) {
    throw new Error('승인 방식 응답이 약속한 형식과 다릅니다.');
  }
  options?.signal?.throwIfAborted(); // Logged out or given up meanwhile.
  noteApprovalMode(view.approvalMode);
  return view;
}

/** The first answer is awaited this long; then the reason is shown and it is asked again. */
const ANSWER_MS = 10_000;
/** After a failed first read: a few soon, then the usual pace. */
const AGAIN_MS = [2_000, 5_000, 15_000];
const USUAL_MS = 60_000;

let watchers = 0;
let failure: string | null = null;
let inFlight: { answer: Promise<ApprovalModeView>; stop: AbortController } | null = null;
const tell = () => listeners.forEach((notify) => notify());

export function approvalModeFailure(error: unknown): string {
  if (error instanceof ApiError) {
    const { status, code } = error.problem;
    if (status === 403) return `이 계정으로는 승인 방식을 볼 수 없다고 서버가 답했습니다. (${code})`;
    if (status === 503) return `서버가 지금 답하지 못했습니다. (${code?.startsWith('NET-') ? 'HTTP 503' : code})`;
    return `서버가 오류로 답했습니다. ${problemText(error.problem)}`;
  }
  return error instanceof TypeError ? '서버에 연결하지 못했습니다.'
    : error instanceof SyntaxError ? '서버의 답을 읽지 못했습니다.'
      : (error as Error | null)?.message || '이유를 알 수 없습니다.';
}

/** Everyone who asks while a read is under way gets that read's answer, so there is never a second one beside it. */
export function readApprovalMode(): Promise<ApprovalModeView> {
  if (inFlight) return inFlight.answer;
  const stop = new AbortController();
  const late = new Error(`서버가 ${ANSWER_MS / 1000}초 안에 답하지 않았습니다.`);
  const timer = setTimeout(() => stop.abort(late), ANSWER_MS);
  const aborted = new Promise<never>((_, reject) => stop.signal.addEventListener('abort', () => reject(stop.signal.reason), { once: true }));
  const mine = { stop, answer: Promise.race([fetchApprovalMode({ signal: stop.signal }), aborted]).then((view) => {
    if (inFlight === mine) failure = null;
    return view;
  }, (error) => {
    if (inFlight === mine) failure = approvalModeFailure(error);
    throw error;
  }).finally(() => {
    clearTimeout(timer);
    if (inFlight === mine) { inFlight = null; tell(); }
  }) };
  inFlight = mine;
  tell();
  return mine.answer;
}

function forget(): void {
  const last = inFlight;
  inFlight = null;
  failure = null;
  last?.stop.abort();
  tell();
}
// The next account may belong to another organisation.
(globalThis.__sv_auth_teardown_listeners ??= new Set()).add(() => { forget(); noteApprovalMode(null); });

/** Keeps the mode read while someone is logged in. A mode once read stays when a later read fails; the server checks every approval itself. */
export function watchApprovalMode(): () => void {
  let stopped = false;
  let failed = 0;
  let timer: ReturnType<typeof setTimeout> | undefined;
  const next = async () => {
    try { await readApprovalMode(); failed = 0; } catch { failed += 1; }
    if (stopped) return;
    const pause = mode === null && AGAIN_MS[failed - 1] || USUAL_MS;
    timer = setTimeout(() => void next(), pause * (1 + Math.random() / 5)); // Screens that failed together do not come back together.
  };
  watchers += 1;
  void next();
  return () => {
    if (stopped) return;
    stopped = true;
    clearTimeout(timer);
    watchers -= 1;
    if (watchers === 0) forget();
  };
}

const subscribe = (listener: () => void) => { listeners.add(listener); return () => { listeners.delete(listener); }; };
const isSingle = () => mode === 'single-operator';

export const useApprovalMode = (): ApprovalMode | null => useSyncExternalStore(subscribe, () => mode, () => mode);
export const useSingleOperatorMode = (): boolean => useSyncExternalStore(subscribe, isSingle, isSingle);
export const singleOperatorMode = isSingle;

/** The portal is asking for the mode and has no answer yet: nothing is approved, and no sentence says how many approve. */
export const approvalModeUnread = (): boolean => watchers > 0 && mode === null;
const readFailure = () => failure;
const isReading = () => inFlight !== null;
export const useApprovalModeUnread = (): boolean => useSyncExternalStore(subscribe, approvalModeUnread, approvalModeUnread);
export const useApprovalModeFailure = (): string | null => useSyncExternalStore(subscribe, readFailure, readFailure);
export const useApprovalModeReading = (): boolean => useSyncExternalStore(subscribe, isReading, isReading);
