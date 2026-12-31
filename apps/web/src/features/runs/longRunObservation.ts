import type { RunResultView } from '@/contracts/types';
import { OUTCOME_UNKNOWN_TEXT, stopConfirmation } from './stopReceipt';

export type LongRunView = NonNullable<RunResultView['longRun']> & { observedAt?: string };

export interface LongRunNotice {
  kind: 'info' | 'error';
  text: string;
}

export interface LongRunTimeoutLimits {
  maxTimeoutSeconds: number;
  renewable: boolean;
}

export function longRunRemainingSeconds(value: LongRunView): number | null {
  if (!value.observedAt || !value.totalNotAfter) return null;
  const observed = Date.parse(value.observedAt);
  const total = Date.parse(value.totalNotAfter);
  if (!Number.isFinite(observed) || !Number.isFinite(total)) return null;
  return Math.max(0, Math.ceil((total - observed) / 1000));
}

export function isLongRunObservationComplete(result: RunResultView): boolean {
  const terminal = ['succeeded', 'failed', 'cancelled'].includes(result.state);
  if (result.longRun) return terminal && result.longRun.connectionState === 'ended';
  return terminal;
}

/**
 * True when the server says the time limit ended this failed Run. A renewable execution names its own
 * cause: there the receipt's "timeout" can also mean that renewal expired.
 */
export function endedByTimeLimit(result: {
  state?: string | null;
  longRun?: { connectionState?: string; stopCause?: string | null } | null;
  stopReceipt?: { reason?: string } | null;
  evidence?: { action?: string | null } | null;
}): boolean {
  if (result.state !== 'failed' ||
      /^(before-execution|containment|during-execution)\./.test(result.evidence?.action ?? '')) return false;
  if (result.longRun) return result.longRun.connectionState === 'ended' && result.longRun.stopCause === 'total_limit';
  return result.stopReceipt?.reason === 'timeout';
}

export function longRunStopNotice(result: RunResultView): LongRunNotice | null {
  const value = result.longRun as LongRunView | undefined;
  if (!value) return null;
  const action = result.evidence?.action;
  if (stopConfirmation(result)?.state === 'unknown') return { kind: 'error', text: OUTCOME_UNKNOWN_TEXT };
  if (action?.startsWith('before-execution.') && value.connectionState !== 'ended') {
    return { kind: 'info', text: '실행 전에 종료되어 장비 정지를 확인하는 중입니다.' };
  }
  if (value.connectionState !== 'ended') {
    if (action === 'containment.kill-switch') {
      return { kind: 'info', text: '운영자의 비상 정지가 요청되어 장비 정지를 확인하는 중입니다.' };
    }
    if (action === 'containment.node-drain') {
      return { kind: 'info', text: '장비 비우기가 요청되어 장비 정지를 확인하는 중입니다.' };
    }
    if (action === 'during-execution.start-unconfirmed') {
      return { kind: 'error', text: '장비가 시작 접수를 확인했는지 알 수 없습니다. 장비 정지를 확인하는 중이며 시작하지 않았다고 단정하지 마세요.' };
    }
    if (action === 'during-execution.renewal-authority-lost') {
      return { kind: 'error', text: '실행 허가를 잃었습니다. 장비 정지를 확인하는 중입니다.' };
    }
    if (value.stopCause === 'cancelled' || result.state === 'cancelled') {
      return { kind: 'info', text: '취소를 요청했고 장비 정지를 확인하는 중입니다.' };
    }
    if (value.stopCause || ['succeeded', 'failed'].includes(result.state)) {
      return { kind: 'info', text: '서버가 종료를 기록했지만 장비 정지는 아직 확인되지 않았습니다.' };
    }
    return null;
  }
  if (!['succeeded', 'failed', 'cancelled'].includes(result.state)) {
    // The stopped attempt is the last one; the Run itself may already wait for the next.
    if (result.state === 'recovering') return { kind: 'info', text: '장비는 멈췄고 저장점부터 이어서 실행하기를 기다립니다.' };
    if (!['running', 'verifying'].includes(result.state)) {
      return { kind: 'info', text: '지난 시도의 장비는 멈췄고 다음 시도의 승인이나 시작을 기다립니다.' };
    }
    return { kind: 'info', text: '장비는 멈췄고 결과를 확인하는 중입니다.' };
  }
  if (action === 'containment.kill-switch') {
    return { kind: 'error', text: '운영자의 비상 정지로 작업이 종료되었습니다.' };
  }
  if (action === 'containment.node-drain') {
    return { kind: 'error', text: '장비 비우기로 작업이 종료되었습니다.' };
  }
  if (action === 'during-execution.start-unconfirmed') {
    return { kind: 'error', text: '장비가 시작 접수를 확인했는지 알 수 없어 작업을 종료했습니다. 시작하지 않았다고 단정하지 마세요.' };
  }
  if (action === 'during-execution.renewal-authority-lost') {
    return { kind: 'error', text: '실행 허가를 잃어 작업이 종료되었습니다.' };
  }
  if (action === 'during-execution.renewal-expired' || value.stopCause === 'renewal_expired') {
    return { kind: 'error', text: '실행 갱신 기한이 지났습니다. 갱신되지 않은 원인은 확인되지 않았습니다.' };
  }
  if (action === 'during-execution.stop-cause-unknown' || value.stopCause === 'unknown' || !value.stopCause) {
    return { kind: 'error', text: '작업이 종료되었지만 원인을 확인할 수 없습니다. 성공이나 취소로 판단하지 마세요.' };
  }
  if (value.stopCause === 'recovered') {
    return { kind: 'error', text: '복구 과정에서 작업이 정리되었습니다. 종료 원인을 단정할 수 없습니다.' };
  }
  if (value.stopCause === 'total_limit') {
    if (endedByTimeLimit(result)) {
      return { kind: 'error', text: '실패 이유: 시간 제한. 승인된 전체 실행 시간이 끝나 작업이 종료되었습니다.' };
    }
    return { kind: 'info', text: '승인된 전체 실행 시간이 끝나 작업이 종료되었습니다.' };
  }
  if (value.stopCause === 'cancelled') {
    return { kind: 'info', text: '사용자가 작업을 취소했습니다.' };
  }
  if (value.stopCause === 'peer_revoked') {
    return { kind: 'error', text: '장비가 제어 서버의 인증 또는 갱신 키를 더 이상 인정하지 않아 작업이 종료되었습니다.' };
  }
  if (value.stopCause === 'not_started') {
    return { kind: 'error', text: '작업이 시작되지 않은 채 종료되었습니다.' };
  }
  if (value.stopCause === 'exited') {
    return result.state === 'succeeded'
      ? { kind: 'info', text: '작업 프로세스가 정상 종료되었습니다.' }
      : { kind: 'error', text: '작업 프로세스가 종료되었습니다. 결과와 실패 증거를 확인하세요.' };
  }
  return { kind: 'error', text: '작업이 종료되었지만 원인을 확인할 수 없습니다. 성공이나 취소로 판단하지 마세요.' };
}

export function evaluateLongRunReconnect(
  before: RunResultView | null,
  after: RunResultView,
  disconnectedAt: number,
  reconnectedAt: number,
): LongRunNotice {
  if (!Number.isFinite(disconnectedAt) || !Number.isFinite(reconnectedAt) || reconnectedAt < disconnectedAt) {
    return { kind: 'error', text: '사용자 연결 단절과 복귀 시각이 없어 재연결 시간을 확인할 수 없습니다.' };
  }
  const elapsed = reconnectedAt - disconnectedAt;
  if (!before || before.runId !== after.runId || !before.longRun || !after.longRun ||
      before.longRun.instanceId !== after.longRun.instanceId || before.attemptCount !== after.attemptCount) {
    return { kind: 'error', text: '같은 작업인지 확인할 수 없습니다. 새 작업은 만들지 않았습니다.' };
  }
  if (elapsed > 60_000) {
    return { kind: 'error', text: `같은 작업에 다시 연결했지만 60초를 초과했습니다 (${Math.ceil(elapsed / 1000)}초).` };
  }
  return { kind: 'info', text: `같은 작업에 다시 연결했습니다 (${Math.ceil(elapsed / 1000)}초).` };
}

export function parseLongRunTimeout(
  input: string,
  limits: LongRunTimeoutLimits,
): { ok: true; value?: number } | { ok: false; error: string } {
  if (input.trim() === '') return { ok: true };
  const value = Number(input);
  if (!Number.isSafeInteger(value) || value <= 0) {
    return { ok: false, error: '최대 실행 시간은 양의 정수(초)로 입력하세요.' };
  }
  if (value > limits.maxTimeoutSeconds) {
    return { ok: false, error: limits.renewable
      ? `운영자가 허용한 최대 ${limits.maxTimeoutSeconds}초를 초과할 수 없습니다.`
      : `이 서버는 긴 작업을 할 수 없는 설정이라 최대 ${limits.maxTimeoutSeconds}초까지만 입력할 수 있습니다.` };
  }
  return { ok: true, value };
}
