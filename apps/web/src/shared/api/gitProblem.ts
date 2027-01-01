import { ApiError } from './client';

/** The server uses one code for several Git refusals; only its detail tells them apart. */
const BY_DETAIL: Record<string, string> = {
  'Verified current Git operator permission required': '이 계정에는 이 Git 작업을 할 권한이 없습니다. 제안과 적용에는 Git 권한이, 승인에는 승인 권한이 필요합니다.',
  'Current operator-configured Git repository required': '이 프로젝트에 연결된 Git 저장소 설정이 없거나 제안 뒤에 바뀌었습니다. 운영자에게 확인하세요.',
  'Independent person and exact Git digest required': '제안한 사람은 자기 제안을 승인할 수 없습니다. 다른 사람이라면 제안을 다시 열어 내용을 확인하세요.',
  'Original Git requester required': '제안한 사람만 원격에 적용할 수 있습니다.',
  'Git proposal expired, dispatched or superseded': '제안이 만료됐거나 이미 처리됐거나 운영 상태가 바뀌어 더 쓸 수 없습니다. 제안을 다시 열어 상태를 확인하세요.',
  'Current independent Git approvals required': '현재 제안에 유효한 독립 승인을 확인할 수 없습니다. 새 제안을 만들어 다시 승인을 받으세요.',
  'Two distinct current Git approvals required': '제안한 사람이 아닌 두 사람의 승인이 아직 모이지 않았습니다.',
  'Workspace changed after Git approval': '승인 뒤에 작업공간이 바뀌어 적용하지 않았습니다. 새 제안을 만들어 다시 승인을 받으세요.',
  'Workspace editing is stopped for approval': '작업공간의 편집이 잠겨 있어 제안하거나 적용할 수 없습니다. 실행 화면에서 재개 상태를 확인하고, 잠금이 풀린 뒤 다시 하세요.',
  'Git proposal contains no file changes': '원격 기준 커밋과 달라진 파일이 없어 제안을 만들지 않았습니다.',
  'Earlier remote publication requires reconciliation': '같은 저장소와 브랜치에 결과를 확인하지 못한 앞선 게시가 있어 적용하지 않았습니다. 그 게시의 결과를 먼저 확인하세요.',
  'Remote publication remains uncertain; manual reconciliation required': '원격 브랜치의 지금 커밋은 이 게시의 결과가 아닙니다. 원격이 게시를 거절했는지, 게시한 뒤 다른 커밋이 올라왔는지는 서버가 알려 주지 않습니다. 저장소 기록을 직접 확인하세요.',
};

const UNKNOWN = '서버의 답을 확인하지 못했습니다. 요청이 처리됐는지 알 수 없습니다. 제안을 다시 열어 상태를 확인하세요.';

/** What happened to a Git request: not allowed, not found at the remote, or not known. Never a guess. */
export function gitProblem(error: unknown): string {
  if (!(error instanceof ApiError)) return UNKNOWN;
  const { status, code, detail } = error.problem;
  const text = status === 401 ? '로그인이 만료되었습니다. 다시 로그인하세요.'
    : BY_DETAIL[detail]
      || (code === 'STORE-0024' ? '서버가 원격 저장소의 답을 확인하지 못했습니다. 이유는 서버가 알려 주지 않습니다. 이미 보낸 게시라면 적용됐는지도 알 수 없습니다.'
        // A failure after the remote write also answers this way, so nothing is claimed about the outcome.
        : status >= 500 || code?.startsWith('NET-') ? UNKNOWN
        : status === 403 ? '이 프로젝트의 Git 작업을 볼 권한이나 바꿀 권한이 없습니다.'
          : status === 404 ? 'Git 제안을 찾을 수 없습니다. 제안 번호와 프로젝트를 확인하세요.'
            : `Git 요청을 마치지 못했습니다. ${detail ? `서버가 알린 이유: ${detail}` : '이유는 서버가 알려 주지 않았습니다.'}`);
  return `${text} (${code || `HTTP ${status}`})`;
}

/** The server started the publication but has no result for it; it may have stopped before sending. It gives no reason, so none is shown. */
export const GIT_UNCONFIRMED = '서버가 게시 절차를 시작했지만 결과를 확인하지 못했습니다. 원격에 적용됐는지는 알 수 없습니다. 이유는 서버가 알려 주지 않습니다. 같은 게시를 다시 보내지 않으니, ‘원격 Git 결과 확인’으로 지금 상태를 확인하세요.';
