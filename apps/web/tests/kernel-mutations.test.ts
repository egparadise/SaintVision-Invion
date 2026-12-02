import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { apiClient, clearAuthToken, setAuthToken } from '@/shared/api/client';
import {
  cancelKernelRun,
  decideApproval,
  StaleAuthSessionError,
  _resetKernelMutationCache,
} from '@/shared/api/kernelMutations';
import { approvalReviewFixture } from './fixtures/approval-review';
import { approvalChallengeFixture } from './fixtures/approval-challenge';

interface Deferred<T> {
  promise: Promise<T>;
  resolve: (value: T) => void;
  reject: (reason?: unknown) => void;
}

function deferred<T>(): Deferred<T> {
  let resolve!: (value: T) => void;
  let reject!: (reason?: unknown) => void;
  const promise = new Promise<T>((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

let traceCount = 0;
vi.mock('@/shared/api/client', async () => {
  const actual = await vi.importActual<typeof import('@/shared/api/client')>('@/shared/api/client');
  return {
    ...actual,
    apiClient: vi.fn(),
    generateTraceId: () => `test-intent-key-${++traceCount}`,
  };
});
const api = vi.mocked(apiClient);
beforeEach(() => {
  api.mockReset();
  clearAuthToken();
  setAuthToken('synthetic-session-default');
  _resetKernelMutationCache();
  traceCount = 0;
});
afterEach(() => {
  clearAuthToken();
  _resetKernelMutationCache();
});

describe('kernel mutation contracts', () => {
  it.each(['approve', 'reject'] as const)('%s obtains a challenge before deciding', async decision => {
    api.mockResolvedValueOnce(approvalChallengeFixture).mockResolvedValueOnce(approvalReviewFixture.approval);
    const result = await decideApproval({
      id: approvalChallengeFixture.approvalId,
      projectId: approvalReviewFixture.approval.projectId,
      actionDigest: approvalReviewFixture.approval.actionDigest,
    }, decision);
    expect(result).toEqual(approvalReviewFixture.approval);
    expect(api.mock.calls).toEqual([
      [`/v1/projects/${approvalReviewFixture.approval.projectId}/approvals/${approvalChallengeFixture.approvalId}/challenge`, { method: 'POST', body: '{}' }],
      [`/v1/projects/${approvalReviewFixture.approval.projectId}/approvals/${approvalChallengeFixture.approvalId}/decision`, {
        method: 'POST', body: JSON.stringify({
          decision,
          nonce: approvalChallengeFixture.nonce,
          actionDigest: approvalReviewFixture.approval.actionDigest,
        }),
        idempotencyKey: 'test-intent-key-1',
      }],
    ]);
  });

  it('preserves the reviewed digest while the challenge is outstanding', async () => {
    const intent = { id: 'approval', projectId: 'project', actionDigest: 'reviewed' };
    api.mockImplementationOnce(async () => {
      intent.actionDigest = 'changed';
      return approvalChallengeFixture;
    }).mockResolvedValueOnce(approvalReviewFixture.approval);
    await decideApproval(intent, 'approve');
    expect(JSON.parse(api.mock.calls[1][1]!.body as string)).toEqual({
      decision: 'approve', nonce: approvalChallengeFixture.nonce, actionDigest: 'reviewed',
    });
  });

  it.each([undefined, ''])('refuses missing action digest %s before requesting a challenge', async actionDigest => {
    await expect(decideApproval({ id: 'approval', projectId: 'project', actionDigest }, 'approve')).rejects.toThrow();
    expect(api).not.toHaveBeenCalled();
  });

  it('does not send a decision after challenge failure', async () => {
    api.mockRejectedValueOnce(new Error('403'));
    await expect(decideApproval({ id: 'approval', projectId: 'project', actionDigest: 'digest' }, 'approve')).rejects.toThrow('403');
    expect(api).toHaveBeenCalledTimes(1);
  });

  it('reads the Run version then sends only the canonical cancel body', async () => {
    api.mockResolvedValueOnce({ runId: 'run', version: 9 }).mockResolvedValueOnce({ state: 'cancelled' });
    await expect(cancelKernelRun('project', 'run')).resolves.toEqual({ state: 'cancelled' });
    expect(api.mock.calls).toEqual([
      ['/v1/projects/project/runs/run'],
      ['/v1/projects/project/runs/run/cancel', { method: 'POST', body: '{"expectedVersion":9}', idempotencyKey: 'test-intent-key-1' }],
    ]);
  });

  it.each([0, undefined, 1.5])('refuses invalid Run version %s', async version => {
    api.mockResolvedValueOnce({ runId: 'run', version });
    await expect(cancelKernelRun('project', 'run')).rejects.toThrow();
    expect(api).toHaveBeenCalledTimes(1);
  });

  it('propagates cancellation failure without another mutation', async () => {
    api.mockResolvedValueOnce({ runId: 'run', version: 9 }).mockRejectedValueOnce(new Error('503'));
    await expect(cancelKernelRun('project', 'run')).rejects.toThrow('503');
    expect(api).toHaveBeenCalledTimes(2);
  });

  it('requires project scope instead of inventing one', async () => {
    await expect(cancelKernelRun(undefined, 'run')).rejects.toThrow();
    expect(api).not.toHaveBeenCalled();
  });

  it('F2: reuses identical Idempotency-Key and payload when retrying cancelKernelRun after failure without refetching Run version', async () => {
    api
      .mockResolvedValueOnce({ runId: 'run-retry', version: 9 })
      .mockRejectedValueOnce(new Error('503 Service Unavailable'));

    await expect(cancelKernelRun('prj-1', 'run-retry')).rejects.toThrow('503 Service Unavailable');
    expect(api).toHaveBeenCalledTimes(2);

    const firstCancelCall = api.mock.calls[1];
    const firstKey = firstCancelCall[1]?.idempotencyKey;
    const firstBody = firstCancelCall[1]?.body;
    expect(firstKey).toBe('test-intent-key-1');
    expect(firstBody).toBe('{"expectedVersion":9}');

    // 2nd attempt (retry): reuses firstKey and firstBody without refetching Run version
    api.mockResolvedValueOnce({ state: 'cancelled' });

    const retryResult = await cancelKernelRun('prj-1', 'run-retry');
    expect(retryResult).toEqual({ state: 'cancelled' });
    expect(api).toHaveBeenCalledTimes(3);

    const retryCancelCall = api.mock.calls[2];
    expect(retryCancelCall[0]).toBe('/v1/projects/prj-1/runs/run-retry/cancel');
    expect(retryCancelCall[1]?.idempotencyKey).toBe(firstKey);
    expect(retryCancelCall[1]?.body).toBe(firstBody);
  });

  it('F2: reuses identical Idempotency-Key and challenge payload when retrying decideApproval after failure', async () => {
    api
      .mockResolvedValueOnce(approvalChallengeFixture)
      .mockRejectedValueOnce(new Error('500 Internal Error'));

    const intent = {
      id: approvalChallengeFixture.approvalId,
      projectId: approvalReviewFixture.approval.projectId,
      actionDigest: approvalReviewFixture.approval.actionDigest,
    };

    await expect(decideApproval(intent, 'approve')).rejects.toThrow('500 Internal Error');
    expect(api).toHaveBeenCalledTimes(2);

    const firstDecisionCall = api.mock.calls[1];
    const firstKey = firstDecisionCall[1]?.idempotencyKey;
    const firstBody = firstDecisionCall[1]?.body;
    expect(firstKey).toBe('test-intent-key-1');

    // 2nd attempt (retry): reuses key and body
    api.mockResolvedValueOnce(approvalReviewFixture.approval);

    const retryResult = await decideApproval(intent, 'approve');
    expect(retryResult).toEqual(approvalReviewFixture.approval);
    expect(api).toHaveBeenCalledTimes(3);

    const retryDecisionCall = api.mock.calls[2];
    expect(retryDecisionCall[1]?.idempotencyKey).toBe(firstKey);
    expect(retryDecisionCall[1]?.body).toBe(firstBody);
  });
  it('M1: non-retryable 409 GRAPH-0003 invalidates cache so subsequent call refetches Run version and generates a new key', async () => {
    // 1st attempt: reads version 9, but cancel fails with non-retryable 409 conflict
    api
      .mockResolvedValueOnce({ runId: 'run-409', version: 9 })
      .mockRejectedValueOnce({
        problem: {
          status: 409,
          code: 'GRAPH-0003',
          title: 'Version Conflict',
          detail: 'Run version was already advanced by another actor',
          retryable: false,
        },
      });

    await expect(cancelKernelRun('prj-1', 'run-409')).rejects.toMatchObject({
      problem: { code: 'GRAPH-0003' },
    });
    expect(api).toHaveBeenCalledTimes(2);
    expect(api.mock.calls[1][1]?.idempotencyKey).toBe('test-intent-key-1');

    // Subsequent click: cache was purged, so it MUST refetch the canonical Run version and issue a new key
    api
      .mockResolvedValueOnce({ runId: 'run-409', version: 10 })
      .mockResolvedValueOnce({ state: 'cancelled' });

    const secondResult = await cancelKernelRun('prj-1', 'run-409');
    expect(secondResult).toEqual({ state: 'cancelled' });
    expect(api).toHaveBeenCalledTimes(4);

    // Call 3 was GET run to read fresh version
    expect(api.mock.calls[2][0]).toBe('/v1/projects/prj-1/runs/run-409');
    // Call 4 was POST cancel with updated expectedVersion 10 and NEW key
    const secondCancelCall = api.mock.calls[3];
    expect(secondCancelCall[1]?.body).toBe('{"expectedVersion":10}');
    expect(secondCancelCall[1]?.idempotencyKey).toBe('test-intent-key-2');
  });

  it('M1: non-retryable 403 AUTH-0034 invalidates decision cache so subsequent call refetches challenge and generates a new key', async () => {
    const intent = {
      id: 'apr-403',
      projectId: 'prj-1',
      actionDigest: 'act-digest-1',
    };

    api
      .mockResolvedValueOnce({ approvalId: 'apr-403', nonce: 'nonce-stale' })
      .mockRejectedValueOnce({
        problem: {
          status: 403,
          code: 'AUTH-0034',
          title: 'Challenge Expired',
          detail: 'Nonce expired or consumed',
          retryable: false,
        },
      });

    await expect(decideApproval(intent, 'approve')).rejects.toMatchObject({
      problem: { code: 'AUTH-0034' },
    });
    expect(api).toHaveBeenCalledTimes(2);

    // Subsequent call must request a fresh challenge and issue a new key
    api
      .mockResolvedValueOnce({ approvalId: 'apr-403', nonce: 'nonce-fresh' })
      .mockResolvedValueOnce({ id: 'apr-403', status: 'approved' });

    await decideApproval(intent, 'approve');
    expect(api).toHaveBeenCalledTimes(4);

    // Call 3 was POST challenge
    expect(api.mock.calls[2][0]).toBe('/v1/projects/prj-1/approvals/apr-403/challenge');
    // Call 4 was POST decision with fresh nonce and NEW key
    const secondDecisionCall = api.mock.calls[3];
    expect(JSON.parse(secondDecisionCall[1]?.body as string).nonce).toBe('nonce-fresh');
    expect(secondDecisionCall[1]?.idempotencyKey).toBe('test-intent-key-2');
  });

  it('C2: retry cannot be overridden by caller-supplied idempotencyKey (cached key is strictly authoritative)', async () => {
    api
      .mockResolvedValueOnce({ runId: 'run-immutable', version: 5 })
      .mockRejectedValueOnce(new Error('503 Service Unavailable'));

    // 1st attempt: emits test-intent-key-1
    await expect(cancelKernelRun('prj-1', 'run-immutable')).rejects.toThrow('503 Service Unavailable');
    expect(api.mock.calls[1][1]?.idempotencyKey).toBe('test-intent-key-1');

    // 2nd attempt passes a different key option: cached key MUST remain authoritative
    api.mockResolvedValueOnce({ state: 'cancelled' });
    await cancelKernelRun('prj-1', 'run-immutable', { idempotencyKey: 'rogue-key-override' });

    expect(api.mock.calls[2][1]?.idempotencyKey).toBe('test-intent-key-1');
  });

  it('C2: auth teardown (clearAuthToken) purges mutation cache across logout/re-login', async () => {
    api
      .mockResolvedValueOnce({ runId: 'run-auth', version: 3 })
      .mockRejectedValueOnce(new Error('500 Server Error'));

    // User A makes a call that fails transiently (cached)
    await expect(cancelKernelRun('prj-1', 'run-auth')).rejects.toThrow('500 Server Error');
    expect(api.mock.calls[1][1]?.idempotencyKey).toBe('test-intent-key-1');

    // User A logs out (triggers onAuthTeardown -> _resetKernelMutationCache)
    clearAuthToken();

    // User B calls same resource: MUST NOT reuse cached key from previous session
    api
      .mockResolvedValueOnce({ runId: 'run-auth', version: 3 })
      .mockResolvedValueOnce({ state: 'cancelled' });

    await cancelKernelRun('prj-1', 'run-auth');
    expect(api).toHaveBeenCalledTimes(4);
    // Call 4 must use fresh key test-intent-key-2
    expect(api.mock.calls[3][1]?.idempotencyKey).toBe('test-intent-key-2');
  });

  describe('Session-epoch binding for async mutation continuations & caches', () => {
    it.each(['logout', 'replacement'] as const)(
      'cancelKernelRun stops before caching or issuing POST /cancel after %s while GET run is in flight',
      async (transition) => {
        setAuthToken('synthetic-cancel-session-alpha');
        const getRunDeferred = deferred<{ runId: string; version: number }>();
        api.mockImplementationOnce(() => getRunDeferred.promise);

        const stalePending = cancelKernelRun('prj-1', 'run-epoch-1');
        expect(api).toHaveBeenCalledTimes(1);
        expect(api.mock.calls[0][0]).toBe('/v1/projects/prj-1/runs/run-epoch-1');

        if (transition === 'logout') {
          clearAuthToken();
        } else {
          setAuthToken('synthetic-cancel-session-beta');
        }

        getRunDeferred.resolve({ runId: 'run-epoch-1', version: 7 });
        await expect(stalePending).rejects.toBeInstanceOf(StaleAuthSessionError);

        // Stale continuation must NOT issue POST /cancel.
        expect(api).toHaveBeenCalledTimes(1);

        // A new session call must NOT observe any stale cached entry and must refetch Run version + issue fresh key.
        setAuthToken('synthetic-cancel-session-gamma');
        api
          .mockResolvedValueOnce({ runId: 'run-epoch-1', version: 8 })
          .mockResolvedValueOnce({ state: 'cancelled' });

        await expect(cancelKernelRun('prj-1', 'run-epoch-1')).resolves.toEqual({ state: 'cancelled' });
        expect(api).toHaveBeenCalledTimes(3);
        expect(api.mock.calls[1][0]).toBe('/v1/projects/prj-1/runs/run-epoch-1');
        expect(api.mock.calls[2][0]).toBe('/v1/projects/prj-1/runs/run-epoch-1/cancel');
        expect(api.mock.calls[2][1]?.body).toBe('{"expectedVersion":8}');
        expect(api.mock.calls[2][1]?.idempotencyKey).toBe('test-intent-key-1');
      },
    );

    it.each(['resolve', 'non-retryable-reject'] as const)(
      'cancelKernelRun stale POST /cancel settlement (%s) after replacement does not clear current-session cache',
      async (settlement) => {
        setAuthToken('synthetic-cancel-session-alpha');
        const staleCancelDeferred = deferred<{ state: string }>();
        api
          .mockResolvedValueOnce({ runId: 'run-overlap', version: 5 })
          .mockImplementationOnce(() => staleCancelDeferred.promise);

        // Session A finishes GET run and dispatches POST /cancel (in-flight).
        const stalePending = cancelKernelRun('prj-1', 'run-overlap');
        await vi.waitFor(() => expect(api).toHaveBeenCalledTimes(2));
        expect(api.mock.calls[1][1]?.idempotencyKey).toBe('test-intent-key-1');

        // Token replacement switches to Session B.
        setAuthToken('synthetic-cancel-session-beta');

        // Session B calls cancelKernelRun on the SAME resource and hits a transient 503 -> caches test-intent-key-2.
        api
          .mockResolvedValueOnce({ runId: 'run-overlap', version: 6 })
          .mockRejectedValueOnce(new Error('503 Service Unavailable'));

        await expect(cancelKernelRun('prj-1', 'run-overlap')).rejects.toThrow('503 Service Unavailable');
        expect(api).toHaveBeenCalledTimes(4);
        expect(api.mock.calls[3][1]?.idempotencyKey).toBe('test-intent-key-2');
        expect(api.mock.calls[3][1]?.body).toBe('{"expectedVersion":6}');

        // Now Session A's stale POST /cancel settles AFTER Session B cached its own entry.
        if (settlement === 'resolve') {
          staleCancelDeferred.resolve({ state: 'cancelled' });
        } else {
          staleCancelDeferred.reject({
            problem: {
              status: 409,
              code: 'GRAPH-0003',
              title: 'Version Conflict',
              detail: 'Stale conflict from previous session',
              retryable: false,
            },
          });
        }
        await expect(stalePending).rejects.toBeInstanceOf(StaleAuthSessionError);

        // Session B retries: its cache MUST remain intact (no GET refetch, exact key test-intent-key-2 reused).
        api.mockResolvedValueOnce({ state: 'cancelled' });
        await expect(cancelKernelRun('prj-1', 'run-overlap')).resolves.toEqual({ state: 'cancelled' });
        expect(api).toHaveBeenCalledTimes(5);
        expect(api.mock.calls[4][0]).toBe('/v1/projects/prj-1/runs/run-overlap/cancel');
        expect(api.mock.calls[4][1]?.idempotencyKey).toBe('test-intent-key-2');
        expect(api.mock.calls[4][1]?.body).toBe('{"expectedVersion":6}');
      },
    );

    it.each(['logout', 'replacement'] as const)(
      'decideApproval stops before caching or issuing POST /decision after %s while POST /challenge is in flight',
      async (transition) => {
        setAuthToken('synthetic-approval-session-alpha');
        const challengeDeferred = deferred<typeof approvalChallengeFixture>();
        api.mockImplementationOnce(() => challengeDeferred.promise);

        const intent = {
          id: approvalChallengeFixture.approvalId,
          projectId: approvalReviewFixture.approval.projectId,
          actionDigest: approvalReviewFixture.approval.actionDigest,
        };

        const stalePending = decideApproval(intent, 'approve');
        expect(api).toHaveBeenCalledTimes(1);
        expect(api.mock.calls[0][0]).toContain('/challenge');

        if (transition === 'logout') {
          setAuthToken(null);
        } else {
          setAuthToken('synthetic-approval-session-beta');
        }

        challengeDeferred.resolve(approvalChallengeFixture);
        await expect(stalePending).rejects.toBeInstanceOf(StaleAuthSessionError);

        // Stale continuation must NOT issue POST /decision.
        expect(api).toHaveBeenCalledTimes(1);

        // New session must request a fresh challenge and issue a fresh idempotency key.
        setAuthToken('synthetic-approval-session-gamma');
        api
          .mockResolvedValueOnce({ ...approvalChallengeFixture, nonce: 'nonce-session-gamma' })
          .mockResolvedValueOnce(approvalReviewFixture.approval);

        await expect(decideApproval(intent, 'approve')).resolves.toEqual(approvalReviewFixture.approval);
        expect(api).toHaveBeenCalledTimes(3);
        expect(api.mock.calls[1][0]).toContain('/challenge');
        expect(api.mock.calls[2][0]).toContain('/decision');
        expect(JSON.parse(api.mock.calls[2][1]!.body as string).nonce).toBe('nonce-session-gamma');
        expect(api.mock.calls[2][1]?.idempotencyKey).toBe('test-intent-key-1');
      },
    );

    it.each(['resolve', 'non-retryable-reject'] as const)(
      'decideApproval stale POST /decision settlement (%s) after replacement does not clear current-session cache',
      async (settlement) => {
        setAuthToken('synthetic-approval-session-alpha');
        const staleDecisionDeferred = deferred<typeof approvalReviewFixture.approval>();
        api
          .mockResolvedValueOnce({ ...approvalChallengeFixture, nonce: 'nonce-session-alpha' })
          .mockImplementationOnce(() => staleDecisionDeferred.promise);

        const intent = {
          id: approvalChallengeFixture.approvalId,
          projectId: approvalReviewFixture.approval.projectId,
          actionDigest: approvalReviewFixture.approval.actionDigest,
        };

        // Session A obtains challenge and dispatches POST /decision (in-flight).
        const stalePending = decideApproval(intent, 'reject');
        await vi.waitFor(() => expect(api).toHaveBeenCalledTimes(2));
        expect(api.mock.calls[1][1]?.idempotencyKey).toBe('test-intent-key-1');

        // Token replacement switches to Session B.
        setAuthToken('synthetic-approval-session-beta');

        // Session B calls decideApproval on the SAME intent and hits transient 500 -> caches nonce-session-beta + test-intent-key-2.
        api
          .mockResolvedValueOnce({ ...approvalChallengeFixture, nonce: 'nonce-session-beta' })
          .mockRejectedValueOnce(new Error('500 Internal Error'));

        await expect(decideApproval(intent, 'reject')).rejects.toThrow('500 Internal Error');
        expect(api).toHaveBeenCalledTimes(4);
        expect(api.mock.calls[3][1]?.idempotencyKey).toBe('test-intent-key-2');
        expect(JSON.parse(api.mock.calls[3][1]!.body as string).nonce).toBe('nonce-session-beta');

        // Now Session A's stale POST /decision settles AFTER Session B cached its own entry.
        if (settlement === 'resolve') {
          staleDecisionDeferred.resolve(approvalReviewFixture.approval);
        } else {
          staleDecisionDeferred.reject({
            problem: {
              status: 403,
              code: 'AUTH-0034',
              title: 'Challenge Expired',
              detail: 'Stale challenge failure from previous session',
              retryable: false,
            },
          });
        }
        await expect(stalePending).rejects.toBeInstanceOf(StaleAuthSessionError);

        // Session B retries: its cache MUST remain intact (no new /challenge, exact key test-intent-key-2 + nonce-session-beta reused).
        api.mockResolvedValueOnce(approvalReviewFixture.approval);
        await expect(decideApproval(intent, 'reject')).resolves.toEqual(approvalReviewFixture.approval);
        expect(api).toHaveBeenCalledTimes(5);
        expect(api.mock.calls[4][0]).toContain('/decision');
        expect(api.mock.calls[4][1]?.idempotencyKey).toBe('test-intent-key-2');
        expect(JSON.parse(api.mock.calls[4][1]!.body as string).nonce).toBe('nonce-session-beta');
      },
    );

    it('preserves normal same-session behavior across idempotent same-token setAuthToken calls', async () => {
      setAuthToken('synthetic-same-session-token');
      api
        .mockResolvedValueOnce({ runId: 'run-same', version: 4 })
        .mockRejectedValueOnce(new Error('503 Service Unavailable'))
        .mockResolvedValueOnce({ state: 'cancelled' });

      await expect(cancelKernelRun('prj-1', 'run-same')).rejects.toThrow('503 Service Unavailable');
      // Setting the identical token is a no-op and must keep the same session epoch and retry cache.
      setAuthToken('synthetic-same-session-token');
      await expect(cancelKernelRun('prj-1', 'run-same')).resolves.toEqual({ state: 'cancelled' });
      expect(api).toHaveBeenCalledTimes(3);
      expect(api.mock.calls[2][1]?.idempotencyKey).toBe('test-intent-key-1');
    });
  });
});
