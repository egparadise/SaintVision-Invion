/** Why the server closed a Run before the work started, by the action it recorded. */
export const BEFORE_EXECUTION_REASONS: Record<string, string> = {
  'before-execution.kill-switch': '킬 스위치 차단으로 노드에 보내기 전에 종료되어 출력 산출물이 생성되지 않았습니다.',
  'before-execution.node-drain': '노드 드레인 차단으로 노드에 보내기 전에 종료되어 출력 산출물이 생성되지 않았습니다.',
  'before-execution.admission-refused': '실행 승인 거절로 노드에 보내기 전에 종료되어 출력 산출물이 생성되지 않았습니다.',
  'before-execution.transmission-refused': '전송 전 거절로 노드에 보내기 전에 종료되어 출력 산출물이 생성되지 않았습니다.',
  'before-execution.start-authority-lost': '실행 시작 권한 상실로 노드에 보내기 전에 종료되어 출력 산출물이 생성되지 않았습니다.',
  'before-execution.reservation-expired': '자원 예약 만료로 노드에 보내기 전에 종료되어 출력 산출물이 생성되지 않았습니다.',
  'before-execution.admission-error': '실행 승인 처리 중 기술 문제로 노드에 보내기 전에 종료되어 출력 산출물이 생성되지 않았습니다.',
  'before-execution.transmission-error': '전송 전 점검의 기술 문제로 노드에 보내기 전에 종료되어 출력 산출물이 생성되지 않았습니다.',
  'before-execution.checkpoint-unsupported': '작업 이미지가 저장점을 지원하지 않아 작업을 시작하지 않았습니다. 운영자에게 저장점을 지원하는 작업 이미지로 바꿔 달라고 요청하세요. 저장점 없이 실행하려면 파일 목록에서 inv-checkpoint-v1.enabled를 빼고 새 실행을 요청하세요.',
};

export function beforeExecutionReason(action: string | null | undefined): string | null {
  if (!action?.startsWith('before-execution.')) return null;
  return Object.hasOwn(BEFORE_EXECUTION_REASONS, action) ? BEFORE_EXECUTION_REASONS[action]!
    : '노드에 보내기 전에 종료되어 출력 산출물이 생성되지 않았습니다.';
}
