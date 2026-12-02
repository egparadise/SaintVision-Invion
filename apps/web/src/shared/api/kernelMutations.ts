import {
  apiClient,
  generateTraceId,
  getAuthSessionState,
  onAuthSessionChange,
  onAuthTeardown,
} from './client';
import type {
  ApprovalChallenge,
  ApprovalDecisionInput,
  ApprovalView,
  ControlRunDetail,
} from '../../../../../packages/contracts-ts/src';

export class StaleAuthSessionError extends Error {
  readonly code = 'AUTH-SESSION-CHANGED';

  constructor(message = '인증 세션이 변경되어 요청이 중단되었습니다. 다시 시도하세요.') {
    super(message);
    this.name = 'StaleAuthSessionError';
  }
}

interface ApprovalIntent {
  id: string;
  projectId?: string;
  actionDigest?: string;
}

function scope(projectId: string | undefined): string {
  if (!projectId) throw new Error('프로젝트를 확인한 뒤 다시 시도하세요.');
  return `/v1/projects/${encodeURIComponent(projectId)}`;
}

interface CachedCancellation {
  idempotencyKey: string;
  expectedVersion: number;
  sessionEpoch: number;
  resetGeneration: number;
}

const cancelMutationCache = new Map<string, CachedCancellation>();

interface CachedDecision {
  idempotencyKey: string;
  input: ApprovalDecisionInput;
  sessionEpoch: number;
  resetGeneration: number;
}

const decisionMutationCache = new Map<string, CachedDecision>();

let cacheResetGeneration = 0;

function readAuthSessionEpoch(): number {
  return getAuthSessionState().epoch;
}

function isSessionCurrent(initiatingEpoch: number, initiatingResetGeneration: number): boolean {
  return (
    readAuthSessionEpoch() === initiatingEpoch &&
    cacheResetGeneration === initiatingResetGeneration
  );
}

function assertSessionCurrent(initiatingEpoch: number, initiatingResetGeneration: number): void {
  if (!isSessionCurrent(initiatingEpoch, initiatingResetGeneration)) {
    throw new StaleAuthSessionError();
  }
}

export function _resetKernelMutationCache() {
  cacheResetGeneration += 1;
  cancelMutationCache.clear();
  decisionMutationCache.clear();
}

// Invariant: Bind mutation cache lifetime to auth session lifecycle (C2)
onAuthTeardown(() => {
  _resetKernelMutationCache();
});

onAuthSessionChange(() => {
  _resetKernelMutationCache();
});

/**
 * Determines whether a mutation failure should preserve the idempotency cache for retry.
 * Invariant:
 * - Network errors or transient 5xx/408/429 (or retryable: true) keep the cached key & payload.
 * - Non-retryable final errors (409 GRAPH-0003, 403 AUTH-0034, 422, or retryable: false)
 *   MUST invalidate the cache so subsequent user clicks re-query canonical state (M1).
 */
function isRetryableMutationError(err: any): boolean {
  const isProblem = !!err?.problem;
  const status = err?.problem?.status;
  const retryableFlag = err?.problem?.retryable;

  if (!isProblem) {
    // Network error (timeout, network drop before HTTP response)
    return true;
  }
  if (retryableFlag === false) {
    // Explicitly marked non-retryable by server (e.g. 409 GRAPH-0003, 403 AUTH-0034, 422)
    return false;
  }
  if (status === 408 || status === 429 || (typeof status === 'number' && status >= 500)) {
    // Transient server or rate-limit errors
    return true;
  }
  if (retryableFlag === true && status !== 409 && status !== 403 && status !== 422) {
    return true;
  }
  // Other 4xx client errors (400, 401, 403, 404, 409, 422)
  return false;
}

/** The displayed action digest stays fixed across the challenge roundtrip. Reuses Idempotency-Key on retry. */
export async function decideApproval(
  intent: ApprovalIntent,
  decision: 'approve' | 'reject',
  options?: { idempotencyKey?: string }
) {
  const initiatingEpoch = readAuthSessionEpoch();
  const initiatingResetGeneration = cacheResetGeneration;
  const base = `${scope(intent.projectId)}/approvals/${encodeURIComponent(intent.id)}`;
  const actionDigest = intent.actionDigest;
  if (!actionDigest) throw new Error('승인 내용을 새로고침한 뒤 다시 시도하세요.');

  const opKey = `${intent.projectId ?? ''}:${intent.id}:${decision}:${actionDigest}`;
  let activeEntry: CachedDecision;

  const cached = decisionMutationCache.get(opKey);
  if (
    cached &&
    cached.sessionEpoch === initiatingEpoch &&
    cached.resetGeneration === initiatingResetGeneration
  ) {
    // Invariant: Once dispatched, retry uses the authoritative cached key and payload (C2)
    activeEntry = cached;
  } else {
    let challenge: ApprovalChallenge;
    try {
      challenge = await apiClient<ApprovalChallenge>(`${base}/challenge`, {
        method: 'POST', body: JSON.stringify({}),
      });
    } catch (err) {
      assertSessionCurrent(initiatingEpoch, initiatingResetGeneration);
      throw err;
    }
    assertSessionCurrent(initiatingEpoch, initiatingResetGeneration);
    if (!challenge?.nonce) throw new Error('승인 확인 정보를 받지 못했습니다.');
    const idempotencyKey = options?.idempotencyKey || generateTraceId();
    const input: ApprovalDecisionInput = { decision, nonce: challenge.nonce, actionDigest };
    activeEntry = {
      idempotencyKey,
      input,
      sessionEpoch: initiatingEpoch,
      resetGeneration: initiatingResetGeneration,
    };
    decisionMutationCache.set(opKey, activeEntry);
  }

  assertSessionCurrent(initiatingEpoch, initiatingResetGeneration);

  try {
    const result = await apiClient<ApprovalView>(`${base}/decision`, {
      method: 'POST',
      body: JSON.stringify(activeEntry.input),
      idempotencyKey: activeEntry.idempotencyKey,
    });
    if (
      isSessionCurrent(initiatingEpoch, initiatingResetGeneration) &&
      decisionMutationCache.get(opKey) === activeEntry
    ) {
      decisionMutationCache.delete(opKey);
    }
    assertSessionCurrent(initiatingEpoch, initiatingResetGeneration);
    return result;
  } catch (err) {
    if (
      !isRetryableMutationError(err) &&
      isSessionCurrent(initiatingEpoch, initiatingResetGeneration) &&
      decisionMutationCache.get(opKey) === activeEntry
    ) {
      decisionMutationCache.delete(opKey);
    }
    assertSessionCurrent(initiatingEpoch, initiatingResetGeneration);
    throw err;
  }
}

/** Read the current version; never retry a mutation through an alternate route. Reuses Idempotency-Key and payload on retry. */
export async function cancelKernelRun(
  projectId: string | undefined,
  runId: string,
  options?: { idempotencyKey?: string }
) {
  const initiatingEpoch = readAuthSessionEpoch();
  const initiatingResetGeneration = cacheResetGeneration;
  const base = `${scope(projectId)}/runs/${encodeURIComponent(runId)}`;
  const opKey = `${projectId ?? ''}:${runId}`;

  let activeEntry: CachedCancellation;

  const cached = cancelMutationCache.get(opKey);
  if (
    cached &&
    cached.sessionEpoch === initiatingEpoch &&
    cached.resetGeneration === initiatingResetGeneration
  ) {
    // Invariant: Once dispatched, retry uses the authoritative cached key and payload (C2)
    activeEntry = cached;
  } else {
    let current: ControlRunDetail;
    try {
      current = await apiClient<ControlRunDetail>(base);
    } catch (err) {
      assertSessionCurrent(initiatingEpoch, initiatingResetGeneration);
      throw err;
    }
    assertSessionCurrent(initiatingEpoch, initiatingResetGeneration);
    if (current?.runId !== runId || !Number.isSafeInteger(current.version) || current.version < 1) {
      throw new Error('실행 버전을 확인하지 못했습니다. 새로고침한 뒤 다시 시도하세요.');
    }
    const idempotencyKey = options?.idempotencyKey || generateTraceId();
    const expectedVersion = current.version;
    activeEntry = {
      idempotencyKey,
      expectedVersion,
      sessionEpoch: initiatingEpoch,
      resetGeneration: initiatingResetGeneration,
    };
    cancelMutationCache.set(opKey, activeEntry);
  }

  assertSessionCurrent(initiatingEpoch, initiatingResetGeneration);

  try {
    const result = await apiClient(`${base}/cancel`, {
      method: 'POST',
      body: JSON.stringify({ expectedVersion: activeEntry.expectedVersion }),
      idempotencyKey: activeEntry.idempotencyKey,
    });
    if (
      isSessionCurrent(initiatingEpoch, initiatingResetGeneration) &&
      cancelMutationCache.get(opKey) === activeEntry
    ) {
      cancelMutationCache.delete(opKey);
    }
    assertSessionCurrent(initiatingEpoch, initiatingResetGeneration);
    return result;
  } catch (err) {
    if (
      !isRetryableMutationError(err) &&
      isSessionCurrent(initiatingEpoch, initiatingResetGeneration) &&
      cancelMutationCache.get(opKey) === activeEntry
    ) {
      cancelMutationCache.delete(opKey);
    }
    assertSessionCurrent(initiatingEpoch, initiatingResetGeneration);
    throw err;
  }
}
