import { ApiError } from './client';

/** A resume of this attempt is already frozen, so its files can no longer be edited here. */
export class ResumeAlreadyPreparedError extends Error {}

/** The previous execution has not stopped and settled, so its edit lock must stay. */
export class BindingNotReleasableError extends Error {}

const NOT_RELEASABLE = '앞선 실행이 아직 정리되지 않아 편집 잠금을 풀 수 없습니다. 기기의 정지 확인 뒤 다시 시도하세요.';
const LOCKED = '이 작업공간의 편집이 이미 잠겨 있습니다. 재개를 준비하던 사람이 이어서 진행하거나 잠금을 풀어야 합니다. 그럴 수 없으면 이 실행을 취소하고 새 실행을 시작하세요.';
const ALREADY_PREPARED = '이미 준비된 재개가 있어 이 차수의 파일을 새로 열 수 없습니다. 실행 화면의 재개 상태에서 승인과 실행을 이어서 진행하세요.';

const BY_CODE: Record<string, string> = {
  'IDEM-0001': ALREADY_PREPARED,
  'GRAPH-0003': '실행이 지금 파일을 열거나 재개할 수 있는 상태가 아닙니다. 실행 상태를 다시 확인하세요.',
  'GRAPH-0005': '이 실행은 더 재개할 수 없습니다. 허용된 재개 횟수를 다 썼거나 나눠서 도는 실행입니다.',
  'LEASE-0003': '앞선 실행이 쓰던 기기 자원이 아직 풀리지 않았습니다. 잠시 뒤 다시 시도하세요.',
  'RES-0004': '실행이나 체크포인트를 찾을 수 없습니다. 실행 번호를 확인하세요.',
  'STORE-0005': '체크포인트 파일을 저장소에서 읽을 수 없습니다. 운영자에게 알려 주세요.',
  'STORE-0022': '지금 쓸 수 있는 체크아웃이나 재개 기록이 없습니다. 번호를 확인하거나 새 체크아웃을 만드세요.',
};

/** What the server refused, in words the person can act on. The code stays visible for support. */
export function workspaceProblem(error: unknown, otherwise: string): string {
  if (error instanceof ResumeAlreadyPreparedError) return ALREADY_PREPARED;
  if (error instanceof BindingNotReleasableError) return NOT_RELEASABLE;
  if (!(error instanceof ApiError)) return otherwise;
  const { status, code, detail } = error.problem;
  const text = status === 401 ? '로그인이 만료되었습니다. 다시 로그인하세요.'
    : code === 'AUTH-0045' ? '이 실행의 업무 연결이나 권한이 요청과 맞지 않습니다. 잠금을 건 요청자 계정인지, 작업 내용이 바뀌지 않았는지 확인하세요.'
    : code === 'GRAPH-0003' && detail === 'Workspace editing is already stopped' ? LOCKED
    : status === 403 ? '이 프로젝트의 작업을 볼 권한이나 바꿀 권한이 없습니다.'
      : (code && BY_CODE[code]) || otherwise;
  return `${text} (${code || `HTTP ${status}`})`;
}
