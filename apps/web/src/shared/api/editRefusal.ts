import { ApiError } from './client';
import { currentResumption } from './workspaceResume';

const KEPT = '편집한 내용은 이 화면에 그대로 있습니다.';
/** What the server says when the files really moved on. Every other refusal leaves them as they were. */
const CHANGED = ['File changed; reload before editing', 'Editor revision changed; reload before editing'];
const BY_DETAIL: Record<string, string> = {
  'Checkout is already frozen for a Step': '이 체크아웃은 이미 준비된 재개의 입력으로 고정되어 더 고칠 수 없습니다. 실행 화면에서 재개 상태를 확인하세요.',
  'Only a checkout of the stopped current attempt is editable': '실행이 아직 멈추지 않았거나 새 차수가 시작되어 이 체크아웃에 저장할 수 없습니다. 실행 화면에서 상태와 차수를 확인하세요.',
  'Ready Workspace required for editing': '작업공간이 준비 완료 상태가 아니어서 저장할 수 없습니다. 작업공간 상태를 확인하세요.',
};
const BY_CODE: Record<string, string> = {
  'LEASE-0003': '앞선 실행이 쓰던 기기 자원이 아직 반납되지 않았습니다. 반납될 때까지 기다린 뒤 다시 저장하세요.',
  'AUTH-0061': '운영자가 실행을 멈춰 두어 저장할 수 없습니다. 운영자가 다시 열 때까지 기다리세요.',
};

/** Which lock refused the save, as far as the server tells this reader. It never names another holder. */
async function lockedBy(projectId: string, runId: string): Promise<string> {
  try {
    const now = await currentResumption(projectId, runId);
    if (now.runId !== runId) throw new Error('scope');
    if (now.editLock) {
      return '내가 재개를 준비하며 건 편집 잠금이 남아 있습니다. 실행 화면에서 재개 준비를 이어서 하거나, 더 고치려면 ‘편집 잠금 풀기’를 누른 뒤 다시 저장하세요.';
    }
    if (now.preparedResumeId) {
      return `준비된 재개 ${now.preparedResumeId}의 입력으로 고정되어 있습니다. 그 실행이 멈추고 자원이 반납될 때까지 기다리세요.`;
    }
    return '다시 조회한 시점에 이 실행에서 내가 건 편집 잠금은 확인되지 않습니다. 누가 걸었는지는 서버가 알려 주지 않습니다. 그사이 풀렸을 수 있으니 다시 저장해 보고, 계속 잠겨 있으면 잠금을 건 사람이 풀거나 그 재개가 끝날 때까지 기다리세요.';
  } catch {
    return '누가 걸었는지는 확인하지 못했습니다. 실행 화면의 재개 상태를 확인하고, 잠금이 풀린 뒤 다시 저장하세요.';
  }
}

/** Why the server did not take the save (409), and what the person can do about it. */
export async function saveRefusal(projectId: string, runId: string, error: ApiError): Promise<string> {
  const { code, detail } = error.problem;
  if (CHANGED.includes(detail)) {
    return `서버의 체크아웃이 그사이 바뀌었습니다. 편집은 그대로 있습니다. 체크아웃을 다시 열어 바뀐 내용을 확인하세요. (${code || 'HTTP 409'})`;
  }
  const text = detail === 'Workspace editing is stopped for approval'
    ? `작업공간의 편집이 잠겨 있어 저장하지 않았습니다. ${await lockedBy(projectId, runId)}`
    : BY_DETAIL[detail] || (code && BY_CODE[code])
      || `서버가 저장을 거절했습니다. ${detail ? `서버가 알린 이유: ${detail}.` : '이유는 서버가 알려 주지 않았습니다.'}`;
  return `${text} ${KEPT} (${code || 'HTTP 409'})`;
}
