import type { ApprovalMode, OperatorDecision } from '../../../../../packages/contracts-ts/src';

/** What every screen calls an approval that one person gave. It never counts people. */
export const SINGLE_OPERATOR_LABEL = '한 사람 승인 (다른 사람이 확인하지 않음)';

export type SingleRisk = 'normal' | 'high' | 'protective';

export interface SingleOperatorFacts {
  requestId: string;
  risk: SingleRisk;
  /** The server gives no confirmation before this time. */
  notBefore: string;
  operatorDecision: OperatorDecision | null;
}

/** The fields a request carries in the answers of the server; absent from a server that only knows two people. */
export interface ApprovalModeFields {
  approvalMode?: ApprovalMode;
  approvalModeVersion?: number;
  requestId?: string;
  risk?: SingleRisk;
  notBefore?: string;
  operatorDecision?: OperatorDecision | null;
}

export const APPROVAL_MODE_KEYS = [
  'approvalMode', 'approvalModeVersion', 'requestId', 'risk', 'notBefore', 'operatorDecision',
] as const;

const UUID = /^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i;
const instant = (value: unknown): value is string => typeof value === 'string' && Number.isFinite(Date.parse(value));

function isDecision(value: unknown): value is OperatorDecision {
  const it = value as OperatorDecision;
  return typeof value === 'object' && value !== null && ['approve', 'reject', 'protective'].includes(it.decision) &&
    typeof it.operatorSubject === 'string' && it.operatorSubject !== '' && typeof it.selfRequested === 'boolean' && instant(it.decidedAt);
}

/**
 * Null for a request that two people approve. A request in any other state is never guessed: it is refused, so that
 * neither kind is shown or sent as the other. One required approval alone says nothing, as light work needs one too.
 */
export function singleOperatorFacts(row: object): SingleOperatorFacts | null {
  const it = row as ApprovalModeFields & { requiredApprovals?: unknown };
  if (it.approvalMode === undefined || it.approvalMode === 'independent-two') {
    if (!it.operatorDecision) return null;
  } else if (it.approvalMode === 'single-operator' && Number.isSafeInteger(it.approvalModeVersion) && it.approvalModeVersion! >= 1 &&
      (!('requiredApprovals' in it) || it.requiredApprovals === 1) &&
      typeof it.requestId === 'string' && UUID.test(it.requestId) &&
      ['normal', 'high', 'protective'].includes(it.risk as string) && instant(it.notBefore) &&
      (it.operatorDecision === null || isDecision(it.operatorDecision))) {
    return { requestId: it.requestId, risk: it.risk!, notBefore: it.notBefore, operatorDecision: it.operatorDecision };
  }
  throw new Error('이 요청의 승인 방식을 확인하지 못했습니다.');
}

/** Only the fields of the mode, for a view that keeps its own shape. Nothing is added for a request of two people. */
export function approvalModeFields(row: object): ApprovalModeFields {
  if (!singleOperatorFacts(row)) return {};
  return Object.fromEntries(APPROVAL_MODE_KEYS.map((key) => [key, (row as ApprovalModeFields)[key]]));
}
