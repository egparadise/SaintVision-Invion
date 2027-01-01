import type { ContainmentInput, ContainmentView } from '@/contracts/types';
import { ApiError, apiClient, generateTraceId } from './client';
import { APPROVAL_MODE_KEYS, singleOperatorFacts, type ApprovalModeFields } from './singleOperator';

/**
 * Operator containment client: two-person approvals and the controls they unlock.
 * Success codes follow services/control-plane/src/inv/app.py. 202 means the server recorded
 * the change; remaining work may still be settling (`control.settled`).
 */
export type ContainmentOperation = 'kill' | 'clear' | 'drain' | 'resume' | 'quarantine';
export type ContainmentReason = ContainmentInput['reasonCode'];

/** What the requester states about the stop. Only the first two say that something was stopped. */
export const STOPPED_INTERVALS = [
  'after-policy-replacement-without-floor', 'after-container-stop-without-floor',
  'no-renewal-in-progress', 'stop-not-confirmed',
] as const;
export type StoppedInterval = typeof STOPPED_INTERVALS[number];

export interface QuarantineEvidence {
  mode: 'quarantine-before-revoke' | 'already-revoked';
  certificate: string;
  channelVersion: number;
  stoppedInterval: StoppedInterval;
  revokedAt?: string;
}

export interface QuarantineReceipt {
  receiptId: string;
  recordedAt: string;
  approvalDigest: string;
  previousStatus: string;
  nodeId: string;
  reasonCode: ContainmentReason;
  evidence: QuarantineEvidence;
}

export interface ControlView extends ContainmentView {
  channelDisabled?: boolean;
  operatorQuarantineReceipt?: QuarantineReceipt;
}

export interface ControlResult {
  requestId: string;
  operation: ContainmentOperation;
  approvalId: string;
  control: ControlView;
  quarantineReceipt?: QuarantineReceipt;
}

export interface ContainmentProposal {
  operation: ContainmentOperation;
  nodeId: string | null;
  expectedVersion: number;
  reasonCode: ContainmentReason;
  quarantine?: QuarantineEvidence;
}

export interface ContainmentApproval extends ContainmentProposal, ApprovalModeFields {
  approvalId: string;
  gateVersion: number;
  contentDigest: string;
  status: 'pending' | 'approved' | 'rejected' | 'consumed';
  expiresAt: string;
  requiredApprovals: 1 | 2;
  /** Reads carry these two; the answers to a request or a vote do not. */
  requestedBy?: string;
  currentApprovals?: number;
}

export interface PendingApprovals { items: ContainmentApproval[]; truncated: boolean }

/** What the server has on record for a Node's connection; a quarantine request must repeat it. */
export type QuarantineSource = Omit<QuarantineEvidence, 'stoppedInterval'>;

export const CONTAINMENT_SUCCESS_STATUS: Record<ContainmentOperation, number> = {
  kill: 202, clear: 200, drain: 202, resume: 200, quarantine: 202,
};

export const isGlobalOperation = (operation: ContainmentOperation) =>
  operation === 'kill' || operation === 'clear';

const SHA256 = /^[0-9a-f]{64}$/;
const OPERATIONS = ['kill', 'clear', 'drain', 'resume', 'quarantine'];
const REASONS = ['maintenance', 'incident', 'operator_request'];
const APPROVAL_STATES = ['pending', 'approved', 'rejected', 'consumed'];

export const isSha256 = (value: unknown): value is string => typeof value === 'string' && SHA256.test(value);

type Fields = Record<string, unknown>;
const isObject = (value: unknown): value is Fields =>
  typeof value === 'object' && value !== null && !Array.isArray(value);
const hasKeys = (value: Fields, required: string[], optional: string[] = []) =>
  required.every((key) => key in value) &&
  Object.keys(value).every((key) => required.includes(key) || optional.includes(key));
const isCount = (value: unknown, minimum = 0): value is number =>
  typeof value === 'number' && Number.isSafeInteger(value) && value >= minimum;
const isInstant = (value: unknown): value is string =>
  typeof value === 'string' && Number.isFinite(Date.parse(value));

export function isQuarantineEvidence(value: unknown): value is QuarantineEvidence {
  return isObject(value) &&
    hasKeys(value, ['mode', 'certificate', 'channelVersion', 'stoppedInterval'], ['revokedAt']) &&
    (value.mode === 'quarantine-before-revoke' || value.mode === 'already-revoked') &&
    (value.mode === 'already-revoked' ? isInstant(value.revokedAt) : !('revokedAt' in value)) &&
    isSha256(value.certificate) && isCount(value.channelVersion, 1) &&
    (STOPPED_INTERVALS as readonly unknown[]).includes(value.stoppedInterval);
}

export function isQuarantineReceipt(value: unknown): value is QuarantineReceipt {
  return isObject(value) &&
    hasKeys(value, ['receiptId', 'recordedAt', 'approvalDigest', 'previousStatus', 'nodeId', 'reasonCode', 'evidence']) &&
    isValidUuid(value.receiptId) && isInstant(value.recordedAt) && isSha256(value.approvalDigest) &&
    typeof value.previousStatus === 'string' && isValidNodeId(value.nodeId) &&
    REASONS.includes(value.reasonCode as string) && isQuarantineEvidence(value.evidence);
}

/** Checks the two optional node fields; the console's validator covers the required ones. */
export function hasValidQuarantineFields(value: Fields): boolean {
  return (!('channelDisabled' in value) || typeof value.channelDisabled === 'boolean') &&
    (!('operatorQuarantineReceipt' in value) || (isQuarantineReceipt(value.operatorQuarantineReceipt) &&
      value.operatorQuarantineReceipt.nodeId === value.nodeId));
}

export const RFC4122_UUID_REGEX =
  /^[0-9a-f]{8}-[0-9a-f]{4}-[1-5][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i;

export function isValidUuid(id: unknown): id is string {
  return typeof id === 'string' && RFC4122_UUID_REGEX.test(id);
}

export const NODE_ID_REGEX = /^nod_[0-9A-HJKMNP-TV-Z]{26}$/;

export function isValidNodeId(id: unknown): id is string {
  return typeof id === 'string' && NODE_ID_REGEX.test(id);
}

export const MAX_SAFE_CONTRACT_INTEGER = 9007199254740991; // 2^53 - 1 (core.schema.json maximum)

function isValidContractInteger(n: unknown): n is number {
  return (
    typeof n === 'number' &&
    Number.isInteger(n) &&
    n >= 0 &&
    n <= MAX_SAFE_CONTRACT_INTEGER
  );
}

const ALLOWED_CONTAINMENT_VIEW_KEYS = new Set([
  'nodeId',
  'version',
  'killSwitchActive',
  'nodeStatus',
  'activeLeases',
  'pendingDeliveries',
  'unsettledRuns',
  'settled',
  'channelDisabled',
  'operatorQuarantineReceipt',
]);

export function isValidContainmentView(v: unknown): v is ControlView {
  if (!v || typeof v !== 'object' || Array.isArray(v)) return false;
  const o = v as Record<string, unknown>;
  const keys = Object.keys(o);
  for (const k of keys) {
    if (!ALLOWED_CONTAINMENT_VIEW_KEYS.has(k)) return false;
  }
  const validNodeId = o.nodeId === null || isValidNodeId(o.nodeId);
  const validVersion = isValidContractInteger(o.version);
  const validKillSwitch = typeof o.killSwitchActive === 'boolean';
  const validNodeStatus =
    o.nodeStatus === null ||
    o.nodeStatus === 'online' ||
    o.nodeStatus === 'offline' ||
    o.nodeStatus === 'draining' ||
    o.nodeStatus === 'quarantined';
  const validActiveLeases = isValidContractInteger(o.activeLeases);
  const validPendingDeliveries = isValidContractInteger(o.pendingDeliveries);
  const validUnsettledRuns = isValidContractInteger(o.unsettledRuns);
  const validSettled = typeof o.settled === 'boolean';

  return (
    validNodeId &&
    validVersion &&
    validKillSwitch &&
    validNodeStatus &&
    validActiveLeases &&
    validPendingDeliveries &&
    validUnsettledRuns &&
    validSettled &&
    hasValidQuarantineFields(o)
  );
}

const ALLOWED_CONTAINMENT_RESULT_KEYS = new Set([
  'requestId',
  'operation',
  'approvalId',
  'control',
  'quarantineReceipt',
  'accepted',
  'applied',
]);

export function isValidContainmentResult(
  r: unknown,
  expectedOperation: ContainmentOperation,
  expectedApprovalId: string,
  expectedNodeId?: string | null
): r is ControlResult {
  if (!r || typeof r !== 'object' || Array.isArray(r)) return false;
  const res = r as Record<string, unknown>;
  const keys = Object.keys(res);
  for (const k of keys) {
    if (!ALLOWED_CONTAINMENT_RESULT_KEYS.has(k)) return false;
  }

  // A result says what was done, so an answer that it was only noted down is not one.
  if (('accepted' in res && res.accepted !== true) || ('applied' in res && res.applied !== true)) return false;
  if (!isValidUuid(res.requestId)) return false;
  if (res.operation !== expectedOperation) return false;
  if (!isValidUuid(res.approvalId)) return false;
  if (res.approvalId.toLowerCase() !== expectedApprovalId.toLowerCase()) return false;

  if (!isValidContainmentView(res.control)) return false;

  if (expectedOperation === 'kill' || expectedOperation === 'clear') {
    // Global kill-switch route는 nodeId === null 결속
    if (res.control.nodeId !== null) return false;
    const expectedKillSwitchActive = expectedOperation === 'kill';
    if (res.control.killSwitchActive !== expectedKillSwitchActive) return false;
  } else if (expectedOperation === 'drain') {
    // Node-scoped drain: nodeId 일치 & control.nodeStatus 정본 상태 전이 검증 (draining | drained)
    if (expectedNodeId !== undefined) {
      if (res.control.nodeId !== expectedNodeId) return false;
    } else {
      if (res.control.nodeId === null || !isValidNodeId(res.control.nodeId)) return false;
    }
    // operation 'drain'인데 nodeStatus 'online' 등 모순 응답 거부 (정본 enum: online, offline, draining, quarantined)
    if (res.control.nodeStatus !== 'draining') {
      return false;
    }
  } else if (expectedOperation === 'resume') {
    // Node-scoped resume: nodeId 일치 & control.nodeStatus 정본 상태 전이 검증 (online)
    if (expectedNodeId !== undefined) {
      if (res.control.nodeId !== expectedNodeId) return false;
    } else {
      if (res.control.nodeId === null || !isValidNodeId(res.control.nodeId)) return false;
    }
    // operation 'resume'인데 nodeStatus 'draining', 'drained' 등 모순 응답 거부
    if (res.control.nodeStatus !== 'online') {
      return false;
    }
  } else {
    // quarantine: 대상 기기·격리 상태·영수증이 모두 이 요청과 맞아야 한다
    if (!expectedNodeId || res.control.nodeId !== expectedNodeId) return false;
    if (res.control.nodeStatus !== 'quarantined') return false;
    if (!isQuarantineReceipt(res.quarantineReceipt)) return false;
    if (res.quarantineReceipt.nodeId !== expectedNodeId) return false;
  }
  if (expectedOperation !== 'quarantine' && 'quarantineReceipt' in res) return false;

  return true;
}

/** Stopping is applied at once; starting again always waits. A request that says otherwise is not shown as either. */
export const isProtective = (operation: ContainmentOperation) => operation !== 'clear' && operation !== 'resume';

function hasKnownMode(value: Fields): boolean {
  try {
    const single = singleOperatorFacts(value);
    return single
      ? single.risk === (isProtective(value.operation as ContainmentOperation) ? 'protective' : 'high')
      : value.requiredApprovals === 2;
  } catch {
    return false;
  }
}

export function isContainmentApproval(value: unknown): value is ContainmentApproval {
  if (!isObject(value) || !hasKeys(value, ['approvalId', 'operation', 'nodeId', 'expectedVersion', 'gateVersion',
    'reasonCode', 'contentDigest', 'status', 'expiresAt', 'requiredApprovals'],
  ['quarantine', 'requestedBy', 'currentApprovals', ...APPROVAL_MODE_KEYS])) return false;
  const operation = value.operation as ContainmentOperation;
  return isValidUuid(value.approvalId) && OPERATIONS.includes(operation) &&
    (isGlobalOperation(operation) ? value.nodeId === null : isValidNodeId(value.nodeId)) &&
    isCount(value.expectedVersion) && isCount(value.gateVersion) &&
    REASONS.includes(value.reasonCode as string) && isSha256(value.contentDigest) &&
    APPROVAL_STATES.includes(value.status as string) && isInstant(value.expiresAt) &&
    hasKnownMode(value) &&
    (!('requestedBy' in value) || (typeof value.requestedBy === 'string' && value.requestedBy !== '')) &&
    (!('currentApprovals' in value) || (isCount(value.currentApprovals) && value.currentApprovals <= 2)) &&
    (operation === 'quarantine' ? isQuarantineEvidence(value.quarantine) : !('quarantine' in value));
}

export const evidenceText = (value?: QuarantineEvidence) => value
  ? JSON.stringify([value.mode, value.certificate, value.channelVersion, value.stoppedInterval, value.revokedAt ?? null])
  : '';

/** Same fixed content, ignoring the status that votes and use legitimately advance. */
export function isSameApprovalContent(a: ContainmentApproval, b: ContainmentApproval): boolean {
  return a.approvalId === b.approvalId && a.operation === b.operation && a.nodeId === b.nodeId &&
    a.expectedVersion === b.expectedVersion && a.gateVersion === b.gateVersion &&
    a.reasonCode === b.reasonCode && a.contentDigest === b.contentDigest && a.expiresAt === b.expiresAt &&
    singleOperatorFacts(a)?.requestId === singleOperatorFacts(b)?.requestId &&
    evidenceText(a.quarantine) === evidenceText(b.quarantine);
}

export interface CurrentVersions { control: number; gate: number }

/** Why this approval can no longer be used for its own target, or null. */
export function approvalStaleReason(approval: ContainmentApproval, current: CurrentVersions | null, now: number): string | null {
  if (approval.status === 'rejected') return '거절된 승인이라 쓸 수 없습니다.';
  if (approval.status === 'consumed') return '이미 한 번 사용된 승인입니다. 다시 하려면 새로 요청하세요.';
  if (Date.parse(approval.expiresAt) <= now) return '승인 유효 시간이 지났습니다. 새로 요청하세요.';
  if (!current) return '대상의 현재 상태를 확인하지 못해 이 승인을 쓸 수 없습니다.';
  if (current.control !== approval.expectedVersion) {
    return `대상 상태가 바뀌었습니다 (승인 v${approval.expectedVersion}, 현재 v${current.control}). 새로 요청하세요.`;
  }
  if (current.gate !== approval.gateVersion) {
    return `비상 정지 상태가 바뀌었습니다 (승인 v${approval.gateVersion}, 현재 v${current.gate}). 새로 요청하세요.`;
  }
  return null;
}

/** Why an approval already read on this screen does not cover the requested action, or null. */
export function approvalMismatchReason(
  approval: ContainmentApproval,
  action: { operation: ContainmentOperation; nodeId: string | null; expectedVersion: number; reasonCode: ContainmentReason },
): string | null {
  if (approval.operation !== action.operation) return '승인받은 조작과 다릅니다.';
  if (approval.nodeId !== action.nodeId) return '승인받은 대상 기기와 다릅니다.';
  if (approval.reasonCode !== action.reasonCode) return '승인받은 사유와 다릅니다.';
  if (approval.expectedVersion !== action.expectedVersion) return '승인 뒤 대상 상태가 바뀌었습니다.';
  return null;
}

export const newIdempotencyKey = (prefix: string) => `${prefix}_${generateTraceId()}`;

/** The server's own code and words, never replaced by a guess. */
export function serverReason(error: unknown): string {
  if (error instanceof ApiError) {
    const { code, status, title, detail } = error.problem;
    return `[${code} (${status})] ${detail || title}`;
  }
  return error instanceof Error && error.message ? error.message : '서버와 통신하지 못했습니다.';
}

/** The request may have been applied although no usable answer arrived. */
export function isUncertainFailure(error: unknown): boolean {
  if (!(error instanceof ApiError)) return true;
  const { status } = error.problem;
  return status >= 500 || status === 408 || status === 429 || status < 400;
}

const APPROVALS = '/v1/operations/containment-approvals';

function checkedApproval(value: unknown): ContainmentApproval {
  if (!isContainmentApproval(value)) throw new Error('승인 응답 형식이 계약과 다릅니다.');
  return value;
}

export async function proposeContainment(input: ContainmentProposal, idempotencyKey: string): Promise<ContainmentApproval> {
  const approval = checkedApproval(await apiClient<unknown>(APPROVALS, {
    method: 'POST', idempotencyKey, body: JSON.stringify(input), expectedStatus: 201,
  }));
  if (approvalMismatchReason(approval, input) || evidenceText(approval.quarantine) !== evidenceText(input.quarantine)) {
    throw new Error('서버가 만든 승인 요청이 보낸 내용과 다릅니다.');
  }
  return approval;
}

export async function fetchContainmentApproval(approvalId: string): Promise<ContainmentApproval> {
  const approval = checkedApproval(await apiClient<unknown>(
    `${APPROVALS}/${encodeURIComponent(approvalId)}`, { expectedStatus: 200 }));
  if (approval.approvalId.toLowerCase() !== approvalId.toLowerCase()) {
    throw new Error('조회한 번호와 다른 승인이 돌아왔습니다.');
  }
  return approval;
}

/** Requests still waiting for a decision. The server shows them only to people who may approve. */
export async function fetchPendingApprovals(): Promise<PendingApprovals> {
  const value = await apiClient<unknown>(APPROVALS, { expectedStatus: 200 });
  if (!isObject(value) || !hasKeys(value, ['items', 'truncated']) || typeof value.truncated !== 'boolean' ||
      !Array.isArray(value.items) || !value.items.every((item) => isContainmentApproval(item) &&
        item.status === 'pending' && item.requestedBy !== undefined && item.currentApprovals !== undefined)) {
    throw new Error('대기 중인 승인 목록의 형식이 계약과 다릅니다.');
  }
  return { items: value.items as ContainmentApproval[], truncated: value.truncated };
}

export async function fetchQuarantineSource(nodeId: string): Promise<QuarantineSource> {
  const value = await apiClient<unknown>(`/v1/nodes/${encodeURIComponent(nodeId)}/quarantine-source`, { expectedStatus: 200 });
  if (isObject(value) && value.nodeId === nodeId) {
    const { nodeId: _node, ...facts } = value;
    if (!('stoppedInterval' in facts) && isQuarantineEvidence({ ...facts, stoppedInterval: STOPPED_INTERVALS[0] })) {
      return facts as unknown as QuarantineSource;
    }
  }
  throw new Error('기기 연결 기록의 형식이 계약과 다릅니다.');
}

/** Server-side single-use nonce, valid for 60 seconds, bound to the content shown. */
export async function challengeContainment(shown: ContainmentApproval): Promise<string> {
  const value = await apiClient<unknown>(`${APPROVALS}/${encodeURIComponent(shown.approvalId)}/challenge`, {
    method: 'POST', body: '{}', expectedStatus: 200,
  });
  if (!isObject(value) || !hasKeys(value, ['nonce', 'contentDigest']) || !isSha256(value.nonce)) {
    throw new Error('확인 응답 형식이 계약과 다릅니다.');
  }
  if (value.contentDigest !== shown.contentDigest) {
    throw new Error('화면에 보이는 내용과 서버의 승인 내용이 다릅니다. 다시 불러오세요.');
  }
  return value.nonce;
}

export async function decideContainment(
  shown: ContainmentApproval, decision: 'approve' | 'reject', nonce: string, idempotencyKey: string,
): Promise<ContainmentApproval> {
  const approval = checkedApproval(await apiClient<unknown>(
    `${APPROVALS}/${encodeURIComponent(shown.approvalId)}/decision`, {
      method: 'POST', idempotencyKey, expectedStatus: 200,
      body: JSON.stringify({ decision, contentDigest: shown.contentDigest, nonce }),
    }));
  if (!isSameApprovalContent(shown, approval)) throw new Error('결정 응답이 화면의 승인 내용과 다릅니다.');
  return approval;
}

/**
 * A stop by the one operator: the next step is to carry it out. The server refuses the decision without a key.
 * It comes from the request, so sending the same press again is the same decision and a new press, which
 * makes a new request, is a new one.
 */
export async function applyProtective(shown: ContainmentApproval): Promise<ContainmentApproval> {
  const approval = checkedApproval(await apiClient<unknown>(
    `${APPROVALS}/${encodeURIComponent(shown.approvalId)}/decision`, {
      method: 'POST', expectedStatus: 200, idempotencyKey: `containment_protect_${shown.approvalId}`,
      body: JSON.stringify({ decision: 'protective', contentDigest: shown.contentDigest }),
    }));
  if (!isSameApprovalContent(shown, approval)) throw new Error('결정 응답이 화면의 요청 내용과 다릅니다.');
  return approval;
}

export const controlPath = (nodeId: string | null) => nodeId === null
  ? '/v1/operations/kill-switch'
  : `/v1/nodes/${encodeURIComponent(nodeId)}/control`;

function operationPath(operation: ContainmentOperation, nodeId: string | null): string {
  if (operation === 'kill') return '/v1/operations/kill-switch';
  if (operation === 'clear') return '/v1/operations/kill-switch/clear';
  const node = encodeURIComponent(nodeId ?? '');
  if (operation === 'drain') return `/v1/nodes/${node}/drain`;
  if (operation === 'resume') return `/v1/nodes/${node}/resume`;
  return `/v1/nodes/${node}/quarantine`;
}

/**
 * Sends exactly what was approved. The key is derived from the single-use approval, so a
 * retry after a lost answer replays the recorded result instead of acting twice.
 */
export function executeContainment(approval: ContainmentApproval): Promise<unknown> {
  return apiClient<unknown>(operationPath(approval.operation, approval.nodeId), {
    method: 'POST',
    idempotencyKey: `containment_use_${approval.approvalId}`,
    expectedStatus: CONTAINMENT_SUCCESS_STATUS[approval.operation],
    body: JSON.stringify({
      expectedVersion: approval.expectedVersion,
      reasonCode: approval.reasonCode,
      approvalId: approval.approvalId,
      ...(approval.quarantine ? { quarantine: approval.quarantine } : {}),
    }),
  });
}
