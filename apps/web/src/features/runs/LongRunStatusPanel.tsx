import React from 'react';
import type { RunResultView } from '@/contracts/types';
import { stopConfirmation } from './stopReceipt';
import {
  LongRunNotice,
  LongRunView,
  longRunRemainingSeconds,
  longRunStopNotice,
} from './longRunObservation';

function duration(seconds: number | null): string {
  if (seconds === null) return '미확인 (서버 관측 시각 없음)';
  const hours = Math.floor(seconds / 3600);
  const minutes = Math.floor((seconds % 3600) / 60);
  const rest = seconds % 60;
  return hours > 0 ? `${hours}시간 ${minutes}분 ${rest}초` : minutes > 0 ? `${minutes}분 ${rest}초` : `${rest}초`;
}

export const LongRunStatusPanel: React.FC<{
  result: RunResultView;
  reconnectNotice?: LongRunNotice | null;
  cancellationRequested?: boolean;
  canCancel?: boolean;
}> = ({ result, reconnectNotice, cancellationRequested = false, canCancel = false }) => {
  const value = result.longRun as LongRunView | undefined;
  if (!value) return null;
  const observedStop = longRunStopNotice(result);
  const stop = observedStop || (cancellationRequested && value.connectionState !== 'ended'
    ? { kind: 'info' as const, text: '취소를 요청했고 장비 정지를 확인하는 중입니다.' }
    : null);
  // Closed without the Node's receipt: the page stopped reading, so "connected" would only be the last state it got.
  // "lost" stays: the last permission to run is over, and the server has settled that.
  const unsettled = value.connectionState === 'connected' || value.connectionState === 'starting';
  const connection = unsettled && stopConfirmation(result)?.state === 'unknown' ? '정지를 확인할 수 없어 연결 상태를 더 확인하지 않음' : {
    starting: '시작 확인 중',
    connected: '제어 서버와 장비 연결됨',
    lost: '제어 서버와 장비 연결 끊김',
    ended: '종료됨',
  }[value.connectionState];
  return (
    <section aria-labelledby="long-run-status-title" data-testid="long-run-status-panel" style={{
      padding: '14px 16px', marginBottom: '16px',
      borderRadius: 'var(--radius-md)', backgroundColor: 'var(--color-bg-subtle)',
    }}>
      <h3 id="long-run-status-title" style={{ fontSize: '1rem', margin: '0 0 10px' }}>긴 작업 실행 상태</h3>
      <dl style={{ display: 'grid', gridTemplateColumns: 'max-content 1fr', gap: '6px 16px', margin: 0, fontSize: '0.8125rem' }}>
        <dt>마지막으로 확인된 시각</dt>
        <dd data-testid="long-run-last-confirmed" style={{ margin: 0 }}>{value.lastConfirmedAt ? new Date(value.lastConfirmedAt).toLocaleString('ko-KR') : '미확인'}</dd>
        <dt>전체 남은 시간</dt>
        <dd data-testid="long-run-remaining" style={{ margin: 0 }}>{duration(longRunRemainingSeconds(value))}</dd>
        <dt>제어 서버–장비 연결</dt>
        <dd data-testid="long-run-connection" style={{ margin: 0 }}>{connection}</dd>
      </dl>
      {value.connectionState === 'lost' && !stop && (
        <p role="alert" data-testid="long-run-waiting-node" style={{ color: 'var(--color-status-degraded)', marginBottom: 0 }}>
          기기와 연결이 끊겨 기기가 돌아오기를 기다리는 중입니다. 작업이 계속되고 있는지 멈췄는지는 다시 연결된 뒤에 확인됩니다.
          {canCancel && ' 기다리지 않으려면 이 실행을 취소할 수 있습니다. 취소해도 기기의 정지는 다시 연결된 뒤에 확인됩니다.'}
        </p>
      )}
      {stop && <p role="alert" data-testid="long-run-stop-notice" style={{ color: stop.kind === 'error' ? 'var(--color-status-offline)' : 'var(--color-text-primary)' }}>{stop.text}</p>}
      {reconnectNotice && <p role={reconnectNotice.kind === 'error' ? 'alert' : 'status'} data-testid="long-run-reconnect-notice">{reconnectNotice.text}</p>}
    </section>
  );
};
