import { describe, expect, it } from 'vitest';
import type { RunResultView } from '../src/contracts/types';
import {
  evaluateLongRunReconnect,
  longRunRemainingSeconds,
  longRunStopNotice,
  parseLongRunTimeout,
} from '../src/features/runs/longRunObservation';

function result(changes: Record<string, unknown> = {}): RunResultView {
  return {
    source: 'execution-kernel', runId: 'run-long', projectId: 'project', state: 'running', version: 1,
    attemptCount: 1, stateUpdatedAt: '2026-01-01T00:00:00Z', sealed: false, executionConfirmed: false,
    commandId: 'command', nodeId: 'node', stopReceipt: null, evidence: null, completedAt: null,
    output: null, outputAbsentReason: null, resourceReleasePending: true,
    longRun: {
      instanceId: 'instance', connectionState: 'connected', lastConfirmedAt: '2026-01-01T00:00:00Z',
      observedAt: '2026-01-01T00:00:00Z', totalNotAfter: '2026-01-01T01:00:00Z', stopCause: null,
    },
    ...changes,
  } as RunResultView;
}

describe('long run server-time observation', () => {
  it('uses only server observedAt and totalNotAfter for remaining time', () => {
    expect(longRunRemainingSeconds(result().longRun!)).toBe(3600);
    expect(longRunRemainingSeconds({ ...result().longRun!, observedAt: undefined })).toBeNull();
    expect(longRunRemainingSeconds({ ...result().longRun!, observedAt: 'invalid' })).toBeNull();
  });

  it.each([
    ['renewal_expired', '통신이 끊겨'],
    ['total_limit', '전체 실행 시간'],
    ['cancelled', '사용자가 작업을 취소'],
    ['peer_revoked', '장비 인증이 취소'],
  ])('distinguishes stop cause %s', (stopCause, text) => {
    expect(longRunStopNotice(result({ longRun: { ...result().longRun!, stopCause } }))?.text).toContain(text);
  });

  it('does not turn unknown termination into success or cancellation', () => {
    const notice = longRunStopNotice(result({
      state: 'succeeded', longRun: { ...result().longRun!, connectionState: 'ended', stopCause: 'unknown' },
    }));
    expect(notice?.kind).toBe('error');
    expect(notice?.text).toContain('원인을 확인할 수 없습니다');
    expect(notice?.text).toContain('성공이나 취소로 판단하지 마세요');
  });

  it('does not equate unconfirmed start release with not started', () => {
    const value = result({
      state: 'failed',
      evidence: { action: 'during-execution.start-unconfirmed' },
      longRun: { ...result().longRun!, connectionState: 'ended', stopCause: 'not_started' },
    });
    expect(longRunStopNotice(value)?.text).toContain('시작 접수를 확인했는지 알 수 없');
    expect(longRunStopNotice(value)?.text).toContain('시작하지 않았다고 단정하지 마세요');
  });
});

describe('user to CP reconnect observation', () => {
  it('accepts only the same instance and one attempt within 60 seconds', () => {
    expect(evaluateLongRunReconnect(result(), result(), 1000, 5000).text).toContain('같은 작업에 다시 연결');
    expect(evaluateLongRunReconnect(result(), result(), 1000, 61_001).kind).toBe('error');
    expect(evaluateLongRunReconnect(result(), result({ attemptCount: 2 }), 1000, 5000).text).toContain('새 작업은 만들지 않았습니다');
    expect(evaluateLongRunReconnect(result(), result({
      longRun: { ...result().longRun!, instanceId: 'other' },
    }), 1000, 5000).text).toContain('새 작업은 만들지 않았습니다');
  });

  it('reports an already ended execution without creating another', () => {
    const ended = result({
      state: 'cancelled', longRun: { ...result().longRun!, connectionState: 'ended', stopCause: 'cancelled' },
    });
    const notice = evaluateLongRunReconnect(result(), ended, 1000, 5000);
    expect(notice.text).toContain('사용자가 작업을 취소했습니다');
    expect(notice.text).toContain('새 작업은 만들지 않았습니다');
  });

  it('does not mistake CP to Node loss for a user reconnect success', () => {
    const lost = result({ longRun: { ...result().longRun!, connectionState: 'lost' } });
    expect(evaluateLongRunReconnect(result(), lost, 1000, 5000).kind).toBe('error');
  });
});

describe('operator execution time limit', () => {
  it('keeps the existing workload time when input is blank', () => {
    expect(parseLongRunTimeout('', { maxTimeoutSeconds: 100, renewable: false })).toEqual({ ok: true });
  });
  it('rejects non-renewable, non-integer and above-limit changes', () => {
    expect(parseLongRunTimeout('30', { maxTimeoutSeconds: 100, renewable: false }).ok).toBe(false);
    expect(parseLongRunTimeout('1.5', { maxTimeoutSeconds: 100, renewable: true }).ok).toBe(false);
    expect(parseLongRunTimeout('101', { maxTimeoutSeconds: 100, renewable: true }).ok).toBe(false);
    expect(parseLongRunTimeout('100', { maxTimeoutSeconds: 100, renewable: true })).toEqual({ ok: true, value: 100 });
  });
});
