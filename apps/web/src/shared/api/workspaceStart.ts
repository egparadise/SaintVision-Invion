import { singleOperatorFacts } from './singleOperator';
import { apiClient } from './client';
import { calculateSha256 } from '../utils/crypto';
import type { StartRequestIds } from './startRequestIds';
import type {
  ControlRunView,
  WorkspaceStartEnqueueResult,
  WorkspaceStartPrepareInput,
  WorkspaceStartPrepareResult,
  WorkspaceStartReadiness,
  WorkspaceStartView,
  WorkspaceSnapshot,
  WorkloadSpec,
} from '../../../../../packages/contracts-ts/src';

export interface WorkspaceStartFileInput {
  path: string;
  content: string;
}

export interface WorkspaceStartRequest {
  readiness: WorkspaceStartReadiness;
  tenantId: string;
  objective?: string;
  entrypoint: string;
  files: WorkspaceStartFileInput[];
  cpuMillis: number;
  memoryBytes: number;
  gpuCount: number;
  timeoutSeconds?: number;
  terminal?: boolean;
}

export interface WorkspaceStartOperation extends StartRequestIds {
  targetNodeId: string;
  workload: WorkloadSpec;
  snapshotBase64: string;
  objective?: string;
}

const CROCKFORD = '0123456789ABCDEFGHJKMNPQRSTVWXYZ';

function randomId(prefix: string): string {
  const bytes = new Uint8Array(26);
  crypto.getRandomValues(bytes);
  return `${prefix}_${Array.from(bytes, (value) => CROCKFORD[value & 31]).join('')}`;
}

function uuid(): string {
  if (typeof crypto.randomUUID !== 'function') throw new Error('안전한 실행 요청 ID를 만들 수 없습니다.');
  return crypto.randomUUID();
}

function bytesToBase64(bytes: Uint8Array): string {
  let binary = '';
  for (let offset = 0; offset < bytes.length; offset += 8192) {
    binary += String.fromCharCode(...bytes.subarray(offset, offset + 8192));
  }
  return btoa(binary);
}

function asciiJson(value: unknown): string {
  return JSON.stringify(value).replace(/[^\x20-\x7e]/g, (character) =>
    `\\u${character.charCodeAt(0).toString(16).padStart(4, '0')}`);
}

export function canonicalWorkspaceJson(value: unknown): string {
  if (Array.isArray(value)) return `[${value.map(canonicalWorkspaceJson).join(',')}]`;
  if (value && typeof value === 'object') {
    const record = value as Record<string, unknown>;
    return `{${Object.keys(record).sort().map((key) =>
      `${JSON.stringify(key)}:${canonicalWorkspaceJson(record[key])}`).join(',')}}`;
  }
  return asciiJson(value);
}

const INTERPRETERS: Array<[RegExp, RegExp]> = [
  [/^python[\d.]*$/, /\.py$/],
  [/^node$/, /\.[cm]?js$/],
  [/^(ba|da)?sh$/, /\.sh$/],
];

/** The allowed program that can run this file, or undefined. A program this screen does not know may run any file. */
export function programFor(commands: string[], path: string): string | undefined {
  return commands.find((command) => {
    const known = INTERPRETERS.find(([name]) => name.test(command.split('/').pop() || ''));
    return !known || known[1].test(path);
  });
}

// Older servers omit both fields and cannot authorize a terminal.
export function terminalSupport(profile?: WorkspaceStartReadiness['profile']) {
  const reported = profile as (WorkspaceStartReadiness['profile'] & {
    terminalAvailable?: boolean;
    terminalBlockedBy?: string[];
  }) | undefined;
  if (reported?.terminalAvailable === true && reported.renewable && !reported.terminalBlockedBy?.length) {
    return { available: true, reason: '' };
  }
  const reasons = (reported?.terminalBlockedBy ?? []).map((code) =>
    code === 'terminal_disabled' ? '실행 프로필에서 터미널을 허용하지 않습니다.'
      : code === 'renewable_required' ? '터미널에는 갱신 가능한 실행 프로필이 필요합니다.' : code);
  return { available: false, reason: reasons.join(' ') || '서버에서 터미널 실행을 허용하지 않았습니다.' };
}

const GIB = 1024 ** 3;
const CORES = [0.25, 0.5, 1, 2, 4, 8, 16];
const MEMORY_GIB = [0.125, 0.25, 0.5, 1, 2, 4, 8, 16, 32];

function within(sizes: number[], limit: number | undefined): number[] {
  if (limit === undefined) return sizes;
  return Array.from(new Set([...sizes.filter((size) => size < limit), limit]));
}

/** Only sizes the server's profile accepts; its own maximum is always one of them. */
export function startSizes(profile?: WorkspaceStartReadiness['profile']): { cores: number[]; memoryGib: number[] } {
  return {
    cores: within(CORES, profile && profile.maxCpuMillis / 1000),
    memoryGib: within(MEMORY_GIB, profile && profile.maxMemoryBytes / GIB),
  };
}

export function validateFilePath(path: string): void {
  if (!path || path.length > 1024 || path.startsWith('/') || path.includes('\\') || path.includes('\0') ||
      path.split('/').some((part) => !part || part === '.' || part === '..')) {
    throw new Error(`유효하지 않은 Workspace 파일 경로입니다: ${path || '(빈 경로)'}`);
  }
}

async function workspaceSnapshot(
  workspaceId: string,
  inputs: WorkspaceStartFileInput[],
  maxContentBytes: number,
): Promise<WorkspaceSnapshot> {
  const paths = new Set<string>();
  const files = await Promise.all(inputs.map(async (input) => {
    validateFilePath(input.path);
    if (paths.has(input.path)) throw new Error(`중복된 Workspace 파일 경로입니다: ${input.path}`);
    paths.add(input.path);
    const bytes = new TextEncoder().encode(input.content);
    if (bytes.length > maxContentBytes) {
      throw new Error(`${input.path} 파일이 서버 최대 내용 크기 ${maxContentBytes}바이트를 초과합니다.`);
    }
    return {
      path: input.path,
      executable: false,
      sha256: await calculateSha256(bytes),
      sizeBytes: bytes.length,
      dataBase64: bytesToBase64(bytes),
    };
  }));
  files.sort((left, right) => left.path < right.path ? -1 : left.path > right.path ? 1 : 0);
  const directories = new Set<string>();
  for (const file of files) {
    const parts = file.path.split('/');
    for (let length = 1; length < parts.length; length += 1) {
      directories.add(parts.slice(0, length).join('/'));
    }
  }
  return {
    format: 'workspace-snapshot:1', workspaceId,
    directories: Array.from(directories).sort(), files,
  };
}

function validateObjective(request: WorkspaceStartRequest): string | undefined {
  const objective = request.objective;
  if (!request.readiness.objectiveRequired) return undefined;
  const hasControl = objective ? Array.from(objective).some((character) => {
    const code = character.codePointAt(0)!;
    return code <= 31 || (code >= 127 && code <= 159);
  }) : false;
  if (!objective || objective.length > 500 || objective.trim() !== objective || hasControl) {
    throw new Error('실행 목적은 1~500자의 한 줄로 입력하고 앞뒤 공백과 제어 문자를 없애 주세요.');
  }
  return objective;
}

/** The same input keeps the IDs of an earlier attempt whose response was lost, so the server answers it again. */
export async function createWorkspaceStartOperation(
  request: WorkspaceStartRequest,
  earlier?: StartRequestIds | null,
): Promise<WorkspaceStartOperation> {
  const { projectId, workspaceId, profile } = request.readiness;
  if (!request.readiness.canPrepare) throw new Error('서버가 현재 실행 준비 요청을 허용하지 않습니다.');
  if (!profile.imageDigests.length || !profile.commands.length) {
    throw new Error('서버 실행 프로필에 승인된 이미지나 프로그램이 없습니다.');
  }
  if (!Number.isSafeInteger(request.cpuMillis) || request.cpuMillis <= 0 || request.cpuMillis > profile.maxCpuMillis) {
    throw new Error(`CPU 요청은 서버 최대 ${profile.maxCpuMillis}mCPU 이하로 조정해 주세요.`);
  }
  if (!Number.isSafeInteger(request.memoryBytes) || request.memoryBytes <= 0 || request.memoryBytes > profile.maxMemoryBytes) {
    throw new Error(`메모리 요청은 서버 최대 ${profile.maxMemoryBytes}바이트 이하로 조정해 주세요.`);
  }
  if (request.gpuCount !== 0) throw new Error('이 서버 실행 프로필은 GPU 요청 값을 공개하지 않아 GPU 실행을 준비할 수 없습니다.');
  const program = request.entrypoint ? programFor(profile.commands, request.entrypoint) : profile.commands[0];
  if (!program) throw new Error(`서버가 허용한 프로그램으로 실행할 수 없는 파일입니다: ${request.entrypoint}`);
  const timeoutSeconds = request.timeoutSeconds ?? profile.maxTimeoutSeconds;
  if (!Number.isSafeInteger(timeoutSeconds) || timeoutSeconds <= 0 || timeoutSeconds > profile.maxTimeoutSeconds) {
    throw new Error(`실행 시간은 서버 최대 ${profile.maxTimeoutSeconds}초 이하로 입력해 주세요.`);
  }
  const snapshot = await workspaceSnapshot(workspaceId, request.files, profile.maxContentBytes);
  const raw = new TextEncoder().encode(canonicalWorkspaceJson(snapshot));
  if (raw.length > profile.maxSnapshotBytes) {
    throw new Error(`입력 스냅샷이 서버 최대 ${profile.maxSnapshotBytes}바이트를 초과합니다.`);
  }
  const intent: Omit<WorkloadSpec, 'workloadId'> = {
    apiVersion: 'inv.saintvision.ai/v1alpha1', kind: 'Workload',
    tenantId: request.tenantId, projectId, workspaceId,
    resources: { cpuMillis: request.cpuMillis, memoryBytes: request.memoryBytes, gpuCount: 0, minVramBytes: 0 },
    imageDigest: profile.imageDigests[0],
    command: [program, ...(request.entrypoint ? [request.entrypoint] : [])],
    timeoutSeconds,
  };
  const support = terminalSupport(profile);
  if (request.terminal && !support.available) throw new Error(support.reason);
  const objective = validateObjective(request);
  const inputHash = await calculateSha256(new TextEncoder().encode(canonicalWorkspaceJson({
    intent, snapshot, ...(request.terminal ? { terminal: true } : {}), objective: objective ?? null, targetNodeId: profile.nodeId,
  })));
  const ids: StartRequestIds = earlier?.inputHash === inputHash ? earlier : {
    inputHash,
    createKey: `workspace-start-create:${uuid()}`,
    prepareKey: `workspace-start-prepare:${uuid()}`,
    startId: uuid(), workloadId: randomId('wld'),
  };
  return {
    inputHash, createKey: ids.createKey, prepareKey: ids.prepareKey, startId: ids.startId, workloadId: ids.workloadId,
    targetNodeId: profile.nodeId,
    workload: {
      ...intent, workloadId: ids.workloadId,
      // One PTY per start. Reuse its random UUID on retries without storing another identifier.
      ...(request.terminal ? { terminal: {
        sessionId: ids.startId, rows: 24, columns: 80, maxInputBytes: 4096, maxOutputBytes: 8192,
      } } : {}),
    }, snapshotBase64: bytesToBase64(raw), objective,
  };
}

export async function submitWorkspaceStart(
  operation: WorkspaceStartOperation,
): Promise<WorkspaceStartPrepareResult> {
  const { projectId } = operation.workload;
  const base = `/v1/projects/${encodeURIComponent(projectId)}/runs`;
  const run = await apiClient<ControlRunView>(base, {
    method: 'POST', body: JSON.stringify({}), idempotencyKey: operation.createKey, expectedStatus: 201,
  });
  const body: WorkspaceStartPrepareInput = {
    startId: operation.startId, stepId: 'first', expectedVersion: run.version,
    targetNodeId: operation.targetNodeId,
    snapshotBase64: operation.snapshotBase64, workload: operation.workload,
    ...(operation.objective === undefined ? {} : { objective: operation.objective }),
  };
  const prepared = await apiClient<WorkspaceStartPrepareResult>(`${base}/${encodeURIComponent(run.runId)}/start/prepare`, {
    method: 'POST', body: JSON.stringify(body), idempotencyKey: operation.prepareKey, expectedStatus: 201,
  });
  if (prepared.run.runId !== run.runId || prepared.startId !== operation.startId) {
    throw new Error('서버 실행 준비 응답의 Run 또는 start ID가 요청과 다릅니다.');
  }
  return prepared;
}

export async function fetchWorkspaceStart(projectId: string, runId: string): Promise<WorkspaceStartView> {
  return apiClient<WorkspaceStartView>(
    `/v1/projects/${encodeURIComponent(projectId)}/runs/${encodeURIComponent(runId)}/start`);
}

export async function enqueueWorkspaceStart(
  projectId: string,
  runId: string,
  view: WorkspaceStartView,
): Promise<WorkspaceStartEnqueueResult> {
  if (!view.approval || view.approval.status !== 'approved') throw new Error(`${view.approval && singleOperatorFacts(view.approval) ? '운영자의' : '두 사람의'} 승인이 아직 완료되지 않았습니다.`);
  return apiClient<WorkspaceStartEnqueueResult>(
    `/v1/projects/${encodeURIComponent(projectId)}/runs/${encodeURIComponent(runId)}/start/enqueue`, {
      method: 'POST', idempotencyKey: `workspace-start-enqueue:${runId}:${view.startId}`, expectedStatus: 202,
      body: JSON.stringify({
        startId: view.startId, approvalId: view.approval.approvalId, expectedVersion: view.run.version,
      }),
    });
}
