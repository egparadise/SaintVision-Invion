import { approvalModeUnread, singleOperatorMode } from './approvalMode';
import { apiClient, isRouteNotFoundError } from './client';
import { calculateSha256 } from '../utils/crypto';
import { canonicalWorkspaceJson } from './workspaceStart';
import type {
  ApprovalPage, ApprovalView, ControlRunDetail, ControlRunView, WorkloadSpec, WorkspaceStartReadiness,
} from '../../../../../packages/contracts-ts/src';

/**
 * Manual runs of an already committed local model. The server reserves a place, two people approve the frozen
 * input, and only then may the requester start it. A failed model run is repeated by hand in the same way.
 */
export interface ModelRunPrepared {
  run: ControlRunView;
  approval: ApprovalView;
  generation: number;
  nodeId: string;
  snapshotId: string;
  leases: Array<{ leaseId: string; expiresAt: string }>;
}

export interface ModelRunForm {
  modelId: string;
  modelVersion: string;
  registryVersionId: string;
  workspaceId: string;
  /** Empty: the server places the run on one of its configured nodes. */
  nodeId: string;
  program: string;
  /** One argument per entry, passed as they are and never through a shell. */
  args: string[];
  cpuMillis: number;
  memoryBytes: number;
  timeoutSeconds: number;
}

export interface ModelRunIds { inputHash: string; prepareKey: string; workloadId: string }

export interface ModelRunBody {
  modelId?: string;
  modelVersion?: string;
  parentRunId?: string;
  registryVersionId?: string;
  workload: WorkloadSpec;
}

export interface ModelRunOperation { projectId: string; ids: ModelRunIds; body: ModelRunBody }

const CROCKFORD = '0123456789ABCDEFGHJKMNPQRSTVWXYZ';
const newId = (prefix: string) => `${prefix}_${Array.from(
  crypto.getRandomValues(new Uint8Array(26)), (value) => CROCKFORD[value & 31]).join('')}`;

const projectPath = (projectId: string) => `/v1/projects/${encodeURIComponent(projectId)}`;
const runPath = (projectId: string, runId: string) => `${projectPath(projectId)}/runs/${encodeURIComponent(runId)}`;

export const isRunId = (value: string): boolean => /^run_[0-9A-HJKMNP-TV-Z]{26}$/.test(value);

/** Refused in this browser before anything was sent. Any other error may have come after the server took the request. */
export class ModelRunInputError extends Error {}

/** The same input keeps the IDs of an attempt whose answer was lost, so the server answers that one again. */
export async function createModelRunOperation(
  scope: { projectId: string; tenantId: string; parentRunId?: string },
  form: ModelRunForm,
  profile: WorkspaceStartReadiness['profile'],
  earlier?: ModelRunIds | null,
): Promise<ModelRunOperation> {
  const { parentRunId, projectId, tenantId } = scope;
  if (!parentRunId && (!form.modelId.trim() || !form.modelVersion.trim())) {
    throw new ModelRunInputError('모델 ID와 버전을 적어 주세요.');
  }
  if (!form.workspaceId) throw new ModelRunInputError('작업 공간을 골라 주세요.');
  if (!profile.imageDigests.length) throw new ModelRunInputError('서버 실행 설정에 승인된 이미지가 없습니다.');
  if (!profile.commands.includes(form.program)) throw new ModelRunInputError('서버가 허용한 프로그램을 골라 주세요.');
  if (form.args.length === 0 || form.args.length > 127 || form.args.some((arg) => !arg || arg.length > 4096)) {
    throw new ModelRunInputError('명령 인수는 한 칸에 하나씩, 빈칸 없이 127개까지, 인수 하나는 4096자까지 적을 수 있습니다.');
  }
  const within = (value: number, limit: number) => Number.isSafeInteger(value) && value > 0 && value <= limit;
  if (!within(form.cpuMillis, profile.maxCpuMillis)) throw new ModelRunInputError(`CPU는 1~${profile.maxCpuMillis} mCPU로 적어 주세요.`);
  if (!within(form.memoryBytes, profile.maxMemoryBytes)) {
    throw new ModelRunInputError(`메모리는 ${Math.floor(profile.maxMemoryBytes / 1024 ** 2)} MiB까지 적을 수 있습니다.`);
  }
  if (!within(form.timeoutSeconds, profile.maxTimeoutSeconds)) {
    throw new ModelRunInputError(`실행 시간은 1~${profile.maxTimeoutSeconds}초로 적어 주세요.`);
  }
  const intent: Omit<WorkloadSpec, 'workloadId'> = {
    apiVersion: 'inv.saintvision.ai/v1alpha1', kind: 'Workload',
    tenantId, projectId, workspaceId: form.workspaceId,
    resources: { cpuMillis: form.cpuMillis, memoryBytes: form.memoryBytes, gpuCount: 0, minVramBytes: 0 },
    imageDigest: profile.imageDigests[0],
    command: [form.program, ...form.args],
    timeoutSeconds: form.timeoutSeconds,
    ...(form.nodeId ? { targetNodeId: form.nodeId } : {}),
  };
  const subject = {
    ...(parentRunId ? { parentRunId } : { modelId: form.modelId.trim(), modelVersion: form.modelVersion.trim() }),
    ...(form.registryVersionId.trim() ? { registryVersionId: form.registryVersionId.trim() } : {}),
  };
  const inputHash = await calculateSha256(new TextEncoder().encode(canonicalWorkspaceJson({ subject, intent })));
  const ids = earlier?.inputHash === inputHash ? earlier : {
    inputHash, prepareKey: `model-run-prepare:${crypto.randomUUID()}`, workloadId: newId('wld'),
  };
  return { projectId, ids, body: { ...subject, workload: { ...intent, workloadId: ids.workloadId } } };
}

/** Every field this screen goes on to use. An answer without one of them does not tell what was prepared. */
function isPrepared(value: ModelRunPrepared | null | undefined): value is ModelRunPrepared {
  const text = (item: unknown) => typeof item === 'string' && item !== '';
  return text(value?.run?.runId) && value!.approval?.runId === value!.run.runId && text(value!.nodeId)
    && Number.isSafeInteger(value!.generation) && value!.generation >= 1
    && Array.isArray(value!.leases) && value!.leases.length > 0
    && value!.leases.every((lease) => text(lease?.leaseId) && text(lease.expiresAt) && Number.isFinite(Date.parse(lease.expiresAt)));
}

export async function prepareModelRun({ projectId, ids, body }: ModelRunOperation): Promise<ModelRunPrepared> {
  const prepared = await apiClient<ModelRunPrepared>(`${projectPath(projectId)}/model-runs/prepare`, {
    method: 'POST', body: JSON.stringify(body), idempotencyKey: ids.prepareKey, expectedStatus: 201,
  });
  if (!isPrepared(prepared)) {
    throw new Error('서버의 모델 실행 준비 응답을 읽지 못했습니다.');
  }
  return prepared;
}

export async function enqueueModelRun(projectId: string, runId: string, approvalId: string): Promise<void> {
  await apiClient(`${runPath(projectId, runId)}/model-enqueue`, {
    method: 'POST', body: JSON.stringify({ approvalId }),
    idempotencyKey: `model-run-enqueue:${runId}:${approvalId}`, expectedStatus: 202,
  });
}

export interface ModelRunStatus { run: ControlRunDetail; approval: ApprovalView | null }

export async function fetchModelRunStatus(projectId: string, runId: string): Promise<ModelRunStatus> {
  const [run, page] = await Promise.all([
    apiClient<ControlRunDetail>(runPath(projectId, runId)),
    apiClient<ApprovalPage>(`${projectPath(projectId)}/approvals?runId=${encodeURIComponent(runId)}`),
  ]);
  if (run.runId !== runId || !Array.isArray(page.items) || page.items.some((item) => item.runId !== runId)) {
    throw new Error('실행 상태 응답을 읽지 못했습니다.');
  }
  return { run, approval: page.items[page.items.length - 1] ?? null };
}

export interface RetryEligibility { eligible: boolean; reason: string | null }

export async function fetchRetryEligibility(
  projectId: string, runId: string, nodeId?: string,
): Promise<RetryEligibility> {
  return apiClient<RetryEligibility>(`${runPath(projectId, runId)}/model-retry-eligibility${
    nodeId ? `?nodeId=${encodeURIComponent(nodeId)}` : ''}`);
}

/** No run has this ID. A server that can run models answers that the run is missing; reading changes nothing. */
const NO_RUN = `run_${'0'.repeat(26)}`;

/** Null when this server can run models; otherwise why it cannot. */
export async function fetchModelRunBlock(projectId: string): Promise<string | null> {
  try {
    await fetchRetryEligibility(projectId, NO_RUN);
    return null;
  } catch (error) {
    const block = modelRunBlock(error);
    if (block) return block;
    if (problemOf(error)?.code === 'RES-0004') return null;
    throw error;
  }
}

interface Problem { status: number; code?: string; detail?: string; title?: string; retryable?: boolean }
const problemOf = (error: unknown): Problem | undefined => (error as { problem?: Problem } | null)?.problem;

/** Why this server cannot run models at all, or null when the error says something else. */
export function modelRunBlock(error: unknown): string | null {
  const problem = problemOf(error);
  if (isRouteNotFoundError(error) || problem?.status === 405) {
    return '이 서버 버전은 모델 실행을 지원하지 않습니다. 운영자에게 서버 업데이트를 요청하세요.';
  }
  if (problem?.status === 503 && problem.code === 'MODEL-0002') {
    return '이 서버에는 모델 실행이 설정되어 있지 않습니다. 운영자가 서버에 모델 폴더를 등록해야 합니다.';
  }
  if (problem?.status === 503 && problem.code === 'SYS-0001' && problem.detail?.includes('not configured')) {
    return '이 서버에는 작업 실행이 설정되어 있지 않습니다. 운영자에게 확인하세요.';
  }
  return null;
}

/** Why a finished run cannot be repeated by hand. The code stays visible so an operator can look it up. */
export function retryBlockText(code: string | null): string {
  const text: Record<string, string> = {
    'MODEL-0001': '모델 파일을 확인하지 못했습니다. 파일이 바뀌었거나, 고른 노드에 확인된 파일이 없습니다.',
    'MODEL-0002': '이 모델은 이 서버가 정한 입력 크기나 형식에 맞지 않습니다.',
    'MODEL-0003': '이 실행에는 이미 재시도가 하나 있어 더 붙일 수 없습니다. 그 재시도를 취소했거나 시간이 지났어도 마찬가지입니다.',
    'MODEL-0004': '모델 실행이 아니어서 이 방법으로 재시도할 수 없습니다.',
    'MODEL-0005': '모델 파일의 최근 상태를 확인하지 못했습니다. 잠시 뒤 다시 확인하세요.',
    'MODEL-0007': '실패로 끝난 실행이 아니거나, 처음 실행을 포함해 세 번까지인 한도를 다 썼습니다.',
    'LEASE-0003': '앞 실행이 쓰던 자원을 아직 돌려받지 못했습니다. 노드가 종료를 알린 뒤 다시 확인하세요.',
    'LEASE-0004': '서버가 복구된 뒤의 자원 확인이 끝나지 않았습니다. 운영자에게 확인하세요.',
  };
  return `${(code && text[code]) || '서버가 지금은 재시도할 수 없다고 답했습니다. 운영자에게 아래 값을 알려 주세요.'} (${code ?? '이유 없음'})`;
}

export interface ModelRunRefusal {
  kind: 'forbidden' | 'approval-expired' | 'reservation-expired' | 'conflict' | 'no-slot' | 'busy' | 'unavailable' | 'invalid' | 'unknown';
  title: string;
  advice: string;
  detail: string;
}

/** The Node has no room for it. */
const NO_SLOT = ['RES-0001', 'RES-0003'];
/** Refused for the moment, with nothing reserved: too many requests at once, or a Node that answered too late. */
const BUSY = ['RES-0007', 'NODE-0050'];
const SAME_REQUEST = '같은 요청으로 처리되므로 실행이 하나 더 만들어지지 않습니다.';

/**
 * What to do with a preparation that ran out or was refused. A failed run takes one repeat for good, so for a
 * repeat the way on is a new run. `retry` is undefined for a run opened by its ID, which may be either.
 */
export function prepareAgainText(retry: boolean | undefined, single = singleOperatorMode()): string {
  const two = single ? '운영자의 승인을' : approvalModeUnread() ? '승인을' : '두 사람의 승인을';
  const fresh = `AI Model Studio의 '저장된 모델의 새 실행'으로 준비해 ${two} 새로 받으세요.`;
  if (retry === false) return `이 준비를 취소하고 새로 준비해 ${two} 다시 받으세요.`;
  if (retry) return `이 준비를 취소하세요. 취소해도 앞의 실패한 실행은 다시 재시도할 수 없습니다. 더 실행하려면 ${fresh}`;
  return `이 준비를 취소하고 새로 준비하세요. 이 실행이 재시도였다면 앞의 실패한 실행은 다시 재시도할 수 없으니, ${fresh}`;
}

/** What the user is told when a preparation or a start was not accepted. */
export function modelRunRefusal(error: unknown, action: 'prepare' | 'enqueue', retry?: boolean): ModelRunRefusal {
  const problem = problemOf(error);
  const button = action === 'prepare' ? '실행 준비' : '모델 실행 시작';
  const code = problem?.code ?? '';
  const status = problem && problem.status >= 400 ? problem.status : 0;
  const detail = status
    ? `[${status}${code ? ` ${code}` : ''}] ${problem!.detail || problem!.title || '이유 없음'}`
    : (error as Error | null)?.message || '응답 없음';
  const say = (kind: ModelRunRefusal['kind'], title: string, advice: string) => ({ kind, title, advice, detail });

  if (error instanceof ModelRunInputError) return say('invalid', `${button} 요청을 보내지 않았습니다`, '적은 값을 고친 뒤 다시 누르세요.');
  const block = modelRunBlock(error);
  if (block) return say('unavailable', '이 서버에서는 모델을 실행할 수 없습니다', block);
  if (code === 'AUTH-0061') return say('unavailable', '운영자가 새 실행을 멈춰 두었습니다', '운영자가 다시 연 뒤에 누르세요.');
  if (code === 'AUTH-0031') return say('approval-expired', '승인이 끝나지 않았거나 승인 시간이 지났습니다',
    '승인 상태를 다시 확인하세요. 시간이 지났으면 ' + prepareAgainText(retry));
  if (['LEASE-0001', 'LEASE-0002'].includes(code)) return say('reservation-expired', '예약 시간이 지났습니다',
    `준비한 자리는 5분 동안만 잡아 둡니다. ${prepareAgainText(retry)}`);
  if (code === 'RES-0008') return say('unavailable', '프로젝트에 허용된 자원 한도가 정해져 있지 않습니다', '운영자가 한도를 정한 뒤에 누르세요.');
  if (code === 'MODEL-0008') return say('invalid', '등록된 모델 버전을 확인하지 못했습니다',
    "이 서버는 등록된 모델만 실행합니다. '등록 버전 ID'에 이 모델의 등록 버전을 적었는지 확인하세요.");
  if (status === 401 || status === 403) return say('forbidden', '이 요청을 할 권한이 없습니다', action === 'enqueue'
    ? `시작은 준비한 사람만, ${singleOperatorMode() ? '운영자가 ' : approvalModeUnread() ? '' : '두 사람이 '}승인한 뒤에 할 수 있습니다. 프로젝트 관리자에게 권한을 확인하세요.`
    : '이 계정의 실행 요청 권한과 고른 노드, 서버가 허용한 이미지와 자원 한도를 프로젝트 관리자에게 확인하세요.');
  if (BUSY.includes(code)) return say('busy', '서버가 잠시 처리하지 못했습니다',
    `동시에 들어온 요청이 많거나 노드의 응답이 늦을 때 나옵니다. 이 요청으로 예약되거나 실행된 것은 없습니다. 잠시 뒤 '${button}' 단추를 직접 다시 누르세요. ${SAME_REQUEST}`);
  if (NO_SLOT.includes(code)) return say('no-slot', '지금은 실행할 자리가 없습니다',
    `이 요청으로 예약되거나 실행된 것은 없습니다. 다른 실행이 끝난 뒤 '${button}' 단추를 직접 다시 누르세요. ${SAME_REQUEST}`);
  if (code.startsWith('MODEL-') && code !== 'MODEL-0003' && status < 500) return say('conflict', '모델을 확인하지 못해 거절됐습니다', retryBlockText(code));
  if (status === 409) return say('conflict', '다른 요청이 먼저 처리되어 거절됐습니다', code === 'MODEL-0003'
    ? retryBlockText(code)
    : '현재 상태를 다시 확인한 뒤 필요하면 직접 다시 누르세요.');
  if (status === 503) return say('unavailable', '서버가 지금은 처리하지 못했습니다', `잠시 뒤 '${button}' 단추를 직접 다시 누르세요. ${SAME_REQUEST}`);
  if (status && status < 500) return say('invalid', '적은 값을 서버가 받지 않았습니다', '적은 값을 고친 뒤 다시 누르세요.');
  return say('unknown', '요청이 접수됐는지 확인하지 못했습니다',
    `적은 값을 바꾸지 말고 같은 단추를 다시 누르면 앞 요청의 결과를 확인합니다. ${SAME_REQUEST}`);
}
