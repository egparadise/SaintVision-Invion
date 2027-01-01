import React, { useEffect, useRef, useState } from 'react';
import { apiClient } from '@/shared/api/client';
import {
  controlPath, isValidContainmentView, serverReason,
  type ContainmentOperation, type ControlResult, type ControlView, type StoppedInterval,
} from '@/shared/api/containment';

export const OPERATION_LABEL: Record<ContainmentOperation, string> = {
  kill: '비상 정지', clear: '비상 정지 해제', drain: '비우기', resume: '재개', quarantine: '격리',
};

/** Only the first two say that something was stopped; the wording must not suggest it for the others. */
export const STOP_LABEL: Record<StoppedInterval, string> = {
  'after-policy-replacement-without-floor': '갱신 도중 정책을 바꾼 뒤 멈춤',
  'after-container-stop-without-floor': '갱신 도중 컨테이너를 멈춘 뒤',
  'no-renewal-in-progress': '진행 중인 갱신 없음 (멈췄다는 뜻은 아님)',
  'stop-not-confirmed': '멈춤을 확인하지 못함',
};

export const PROGRESS_POLL_MS = 5000;

const remainingWork = (view: ControlView) =>
  `자원 점유 ${view.activeLeases}건 · 전달 대기 ${view.pendingDeliveries}건 · 끝나지 않은 작업 ${view.unsettledRuns}건`;

export function stillApplies(operation: ContainmentOperation, view: ControlView): boolean {
  if (operation === 'kill') return view.killSwitchActive;
  if (operation === 'clear') return !view.killSwitchActive;
  if (operation === 'drain') return view.nodeStatus === 'draining';
  if (operation === 'quarantine') return view.nodeStatus === 'quarantined';
  return view.nodeStatus === 'online';
}

/** Keeps "the server accepted it" apart from "no work is left". */
export const ContainmentProgress: React.FC<{
  result: ControlResult; targetName: string; onView: (view: ControlView) => void;
}> = ({ result, targetName, onView }) => {
  const notify = useRef(onView);
  notify.current = onView;
  const [view, setView] = useState<ControlView>(result.control);
  const [error, setError] = useState<string | null>(null);
  const { operation } = result;
  const nodeId = result.control.nodeId;
  const waits = operation === 'kill' || operation === 'drain' || operation === 'quarantine';
  const applies = stillApplies(operation, view);
  const waiting = waits && applies && !view.settled;

  useEffect(() => {
    if (!waiting) return;
    let active = true;
    const timer = setInterval(async () => {
      try {
        const next = await apiClient<unknown>(controlPath(nodeId), { expectedStatus: 200 });
        if (!active) return;
        if (!isValidContainmentView(next) || next.nodeId !== nodeId) throw new Error('상태 응답 형식이 계약과 다릅니다.');
        setView(next);
        notify.current(next);
        setError(null);
      } catch (cause) {
        if (active) setError(serverReason(cause));
      }
    }, PROGRESS_POLL_MS);
    return () => { active = false; clearInterval(timer); };
  }, [waiting, nodeId]);

  let state: 'accepted' | 'done' | 'superseded';
  let message: string;
  if (!applies) {
    state = 'superseded';
    message = '이 조작 뒤에 다른 조작으로 상태가 다시 바뀌었습니다.';
  } else if (waiting) {
    state = 'accepted';
    message = `서버가 접수했습니다. 아직 끝나지 않았습니다. 남은 작업: ${remainingWork(view)}`;
  } else {
    state = 'done';
    message = waits
      ? '완료되었습니다. 서버 기록에 남은 작업이 없습니다. 기기의 실제 정지까지 확인한 것은 아닙니다.'
      : '완료되었습니다.';
  }

  return (
    <div role="status" data-testid="containment-progress" data-state={state} style={{
      padding: '12px 16px', borderRadius: '6px', fontSize: '13px',
      backgroundColor: 'var(--color-bg-subtle)', color: 'var(--color-text-primary)',
      border: '1px solid var(--color-border-subtle)',
    }}>
      <strong>{OPERATION_LABEL[operation]} · {targetName}</strong>
      <div style={{ marginTop: '4px' }}>{message}</div>
      {result.quarantineReceipt && (
        <div data-testid="quarantine-receipt" style={{ marginTop: '4px', overflowWrap: 'anywhere' }}>
          격리 접수 번호 <code>{result.quarantineReceipt.receiptId}</code> · 서버 기록 시각 {new Date(result.quarantineReceipt.recordedAt).toLocaleString('ko-KR')} · 멈춤 확인: {STOP_LABEL[result.quarantineReceipt.evidence.stoppedInterval]}
        </div>
      )}
      {error && <div role="alert" style={{ marginTop: '4px' }}>진행 상태를 다시 읽지 못했습니다: {error}</div>}
    </div>
  );
};
