/** What the user is told when the start of an approved Run was not accepted. */
export interface StartRefusal {
  title: string;
  advice: string;
  detail: string;
  /** No clear answer: the server may have accepted the request all the same. */
  outcomeUnknown: boolean;
}

export const START_ALREADY_ACCEPTED =
  '서버가 이 실행의 시작을 이미 접수했습니다. 다시 요청하지 않았습니다. 장비 시작과 종료는 실행 결과로 확인합니다.';

export const startAccepted = (state: string): boolean =>
  ['scheduled', 'running', 'verifying', 'succeeded', 'failed', 'recovering'].includes(state);

const SAME_REQUEST = '같은 요청으로 처리되므로 실행이 하나 더 만들어지지 않습니다.';

export function startRefusal(error: unknown): StartRefusal {
  const { problem, message } = (error ?? {}) as {
    problem?: { status: number; code?: string; detail?: string; title?: string; retryable?: boolean }; message?: string;
  };
  const answered = !!problem && problem.status >= 400;
  const outcomeUnknown = !answered || problem.status >= 500;
  const detail = answered
    ? `[${problem.status}${problem.code ? ` ${problem.code}` : ''}] ${problem.detail || problem.title || '이유 없음'}`
    : message || '응답 없음';
  if (answered && problem.retryable) return {
    title: '실행 시작이 접수되지 않았습니다', outcomeUnknown, detail,
    advice: `서버가 지금은 처리하지 못했습니다. 잠시 뒤 '승인된 작업 시작 접수'를 다시 누르세요. ${SAME_REQUEST}`,
  };
  if (outcomeUnknown) return {
    title: '실행 시작이 접수됐는지 확인하지 못했습니다', outcomeUnknown, detail,
    advice: `'승인된 작업 시작 접수'를 다시 눌러도 됩니다. ${SAME_REQUEST}`,
  };
  return {
    title: '실행 시작이 거절됐습니다', outcomeUnknown, detail,
    advice: problem!.status === 403
      ? '이 계정에는 지금 시작할 권한이 없습니다. 같은 단추를 다시 눌러도 바뀌지 않습니다. 프로젝트 관리자에게 권한을 확인하세요.'
      : "같은 단추를 다시 누르는 것만으로는 바뀌지 않습니다. '승인 상태 다시 확인'을 눌러 실행과 승인의 현재 상태를 확인하세요.",
  };
}
