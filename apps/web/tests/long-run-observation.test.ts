import { describe, expect, it } from 'vitest';
import type { RunResultView } from '../src/contracts/types';
import {
  evaluateLongRunReconnect,
  isLongRunObservationComplete,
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

  it('keeps polling after the Node stops until the result reaches a terminal state', () => {
    const verifying = result({
      state: 'verifying',
      longRun: { ...result().longRun!, connectionState: 'ended', stopCause: 'exited' },
    });
    expect(isLongRunObservationComplete(verifying)).toBe(false);
    expect(longRunStopNotice(verifying)?.text).toBe('장비는 멈췄고 결과를 확인하는 중입니다.');
    expect(isLongRunObservationComplete({ ...verifying, state: 'succeeded' })).toBe(true);
    expect(isLongRunObservationComplete({ ...verifying, state: 'failed' })).toBe(true);
    expect(isLongRunObservationComplete({ ...verifying, state: 'cancelled' })).toBe(true);
    expect(isLongRunObservationComplete(result({
      state: 'succeeded', longRun: { ...result().longRun!, connectionState: 'connected' },
    }))).toBe(false);
  });

  it.each([
    ['renewal_expired', '통신이 끊겨'],
    ['total_limit', '전체 실행 시간'],
    ['cancelled', '사용자가 작업을 취소'],
    ['peer_revoked', '장비 인증이 취소'],
  ])('distinguishes stop cause %s', (stopCause, text) => {
    expect(longRunStopNotice(result({
      state: stopCause === 'cancelled' ? 'cancelled' : 'failed',
      longRun: { ...result().longRun!, connectionState: 'ended', stopCause },
    }))?.text).toContain(text);
  });

  it('keeps cancellation, lost authority and unconfirmed start pending until the Node ends', () => {
    const cancelled = result({
      state: 'cancelled', longRun: { ...result().longRun!, stopCause: 'cancelled' },
    });
    expect(longRunStopNotice(cancelled)?.text).toContain('취소를 요청했고 장비 정지를 확인하는 중');
    expect(longRunStopNotice(cancelled)?.text).not.toContain('사용자가 작업을 취소했습니다');
    expect(longRunStopNotice(result({
      state: 'failed', evidence: { action: 'during-execution.renewal-authority-lost' },
    }))?.text).toContain('장비 정지를 확인하는 중');
    expect(longRunStopNotice(result({
      state: 'failed', evidence: { action: 'during-execution.start-unconfirmed' },
    }))?.text).toContain('장비 정지를 확인하는 중');
  });

  it.each([
    ['containment.kill-switch', '비상 정지'],
    ['containment.node-drain', '장비 비우기'],
  ])('does not label %s as a user cancellation', (action, text) => {
    const value = result({
      state: 'cancelled', evidence: { action },
      longRun: { ...result().longRun!, connectionState: 'ended', stopCause: 'cancelled' },
    });
    expect(longRunStopNotice(value)?.text).toContain(text);
    expect(longRunStopNotice(value)?.text).not.toContain('사용자가 작업을 취소');
  });

  it('reports recovered cleanup without inventing a termination cause', () => {
    expect(longRunStopNotice(result({
      state: 'failed', longRun: { ...result().longRun!, connectionState: 'ended', stopCause: 'recovered' },
    }))?.text).toContain('장비 재시작 뒤 작업이 정리되었습니다. 종료 원인을 단정할 수 없습니다');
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
  it('accepts only the same instance and unchanged attempt within 60 seconds', () => {
    expect(evaluateLongRunReconnect(result(), result(), 1000, 5000).text).toContain('같은 작업에 다시 연결');
    expect(evaluateLongRunReconnect(result(), result(), 1000, 61_001).kind).toBe('error');
    const second = result({ attemptCount: 2 });
    expect(evaluateLongRunReconnect(second, second, 1000, 5000).text).toContain('같은 작업에 다시 연결');
    expect(evaluateLongRunReconnect(result(), second, 1000, 5000).text).toContain('새 작업은 만들지 않았습니다');
    expect(evaluateLongRunReconnect(result(), result({
      longRun: { ...result().longRun!, instanceId: 'other' },
    }), 1000, 5000).text).toContain('새 작업은 만들지 않았습니다');
  });

  it('keeps termination wording in the dedicated stop notice', () => {
    const ended = result({
      state: 'cancelled', longRun: { ...result().longRun!, connectionState: 'ended', stopCause: 'cancelled' },
    });
    const notice = evaluateLongRunReconnect(result(), ended, 1000, 5000);
    expect(notice.text).toContain('같은 작업에 다시 연결했습니다 (4초)');
    expect(notice.text).not.toContain('사용자가 작업을 취소했습니다');
    expect(notice.text).not.toContain('새 작업은 만들지 않았습니다');
    expect(longRunStopNotice(ended)?.text).toContain('사용자가 작업을 취소했습니다');
  });

  it('does not turn CP to Node loss into a reconnect failure notice', () => {
    const lost = result({ longRun: { ...result().longRun!, connectionState: 'lost' } });
    const notice = evaluateLongRunReconnect(result(), lost, 1000, 5000);
    expect(notice.kind).toBe('info');
    expect(notice.text).toContain('같은 작업에 다시 연결했습니다 (4초)');
    expect(longRunStopNotice(lost)).toBeNull();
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
