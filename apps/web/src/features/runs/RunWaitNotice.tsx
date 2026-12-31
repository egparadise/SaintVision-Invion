import React from 'react';
import type { RunWaiting } from '@/contracts/types';

const REASONS: Record<RunWaiting['reason'], string> = {
  not_submitted: '승인은 끝났고, 시작 접수가 아직 서버에 없습니다.',
  node_not_assigned: '이 실행을 보낼 노드가 지금 이 프로젝트에 배정되어 있지 않습니다.',
  node_renewal: '이 노드의 정기 갱신 절차가 끝나지 않아 새 실행을 보내지 않습니다.',
  start_deadline_passed: '시작 기한이 지났습니다. 이 실행은 시작하지 않습니다.',
  node_long_run_unsupported: '이 노드는 긴 작업을 받도록 설정되어 있지 않습니다.',
  long_runs_closed: '서버 재배포를 위해 새 긴 작업의 시작을 닫아 두었습니다.',
  node_slots_full: '이 실행이 쓸 수 있는 노드의 동시 실행 자리가 모두 사용 중입니다.',
  node_short_run_active: '이 프로젝트가 같은 노드에 먼저 보낸 짧은 실행이 아직 처리되고 있습니다.',
  no_recorded_blocker: '시작 접수는 되었고, 서버 기록에 시작을 막는 사유는 없습니다.',
};

/** Why a scheduled Run has not started, only as far as the server recorded it. */
export const RunWaitNotice: React.FC<{ waiting?: RunWaiting | null; testId: string }> = ({ waiting, testId }) => {
  if (!waiting) return null;
  const { slots, startNotAfter } = waiting;
  return (
    <p role="status" data-testid={testId} data-reason={waiting.reason} style={{ fontSize: '0.8125rem', margin: '6px 0' }}>
      <strong>시작을 기다리는 이유:</strong>{' '}
      {Object.hasOwn(REASONS, waiting.reason) ? REASONS[waiting.reason] : `화면이 모르는 이유입니다 (${waiting.reason}).`}
      {slots && ` 이 프로젝트가 쓰는 자리 ${slots.usedByProject} / 노드 한도 ${slots.limit}.`}
      {slots && waiting.reason === 'node_slots_full' && slots.usedByProject < slots.limit && ' 나머지 자리는 다른 작업이 사용 중입니다.'}
      {startNotAfter && waiting.reason !== 'start_deadline_passed' &&
        ` 시작 기한은 ${new Date(startNotAfter).toLocaleString('ko-KR')}이며, 그때까지 시작하지 못하면 이 실행은 시작하지 않고 끝납니다.`}
    </p>
  );
};
