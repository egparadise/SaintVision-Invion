import type {
  ApprovalChallenge, ApprovalLoginResult, ApprovalLoginStart, ApprovalReviewView, ApprovalView, ContainmentApprovalView,
  RemoteGitView, ResumeApprovalChanges, SingleChallenge, SingleDocumentView,
} from '../../../../../packages/contracts-ts/src';
import type { ApprovalTarget, ApprovalTransaction } from '@/features/auth/approvalLogin';
import { checkApprovalReview, fetchResumeChanges } from './approvalReview';
import { ApiError, apiClient, type RequestOptions } from './client';
import { isContainmentApproval } from './containment';
import { singleOperatorFacts, type SingleOperatorFacts } from './singleOperator';

const part = encodeURIComponent;
type Decidable = Exclude<ApprovalTarget, { kind: 'measurement' }>;

// Each call says its method and its path in full, so that the check against the server's routes can read them.
const challengePath = (target: Decidable): string => {
  switch (target.kind) {
    case 'run': return `/v1/projects/${part(target.item.projectId ?? '')}/approvals/${part(target.item.id)}/challenge`;
    case 'containment': return `/v1/operations/containment-approvals/${part(target.approvalId)}/challenge`;
    case 'git': return `/v1/projects/${part(target.projectId)}/git/${part(target.operationId)}/challenge`;
    case 'document': return `/v1/operations/single-documents/${part(target.documentId)}/challenge`;
  }
};
const decisionPath = (target: Decidable): string => {
  switch (target.kind) {
    case 'run': return `/v1/projects/${part(target.item.projectId ?? '')}/approvals/${part(target.item.id)}/decision`;
    case 'containment': return `/v1/operations/containment-approvals/${part(target.approvalId)}/decision`;
    case 'git': return `/v1/projects/${part(target.projectId)}/git/${part(target.operationId)}/votes`;
    case 'document': return `/v1/operations/single-documents/${part(target.documentId)}/decision`;
  }
};

export type ConfirmationContent =
  | { kind: 'run'; review: ApprovalReviewView; changes: ResumeApprovalChanges | null }
  | { kind: 'containment'; approval: ContainmentApprovalView }
  | { kind: 'git'; view: RemoteGitView }
  | { kind: 'document'; view: SingleDocumentView };

/** One request as the server has it now, in the same words for all four kinds. */
export interface Confirmation {
  content: ConfirmationContent;
  facts: SingleOperatorFacts;
  digest: string;
  expiresAt: string;
}

const row = (content: ConfirmationContent) =>
  content.kind === 'run' ? content.review.approval : content.kind === 'containment' ? content.approval : content.view;

async function sha256(text: string): Promise<string> {
  const bytes = new Uint8Array(await crypto.subtle.digest('SHA-256', new TextEncoder().encode(text)));
  return Array.from(bytes, (byte) => byte.toString(16).padStart(2, '0')).join('');
}

export function isSingleDocument(view: SingleDocumentView, documentId: string): boolean {
  return view?.documentId === documentId && typeof view.document === 'string' && view.document !== '' &&
    /^[0-9a-f]{64}$/.test(view.contentDigest) && Number.isFinite(Date.parse(view.expiresAt)) && singleOperatorFacts(view) !== null;
}

/** The text on the screen has to be the text the approval is for, so its digest is worked out here again. */
export async function fetchSingleDocument(documentId: string, options: RequestOptions = {}): Promise<SingleDocumentView> {
  const view = await apiClient<SingleDocumentView>(`/v1/operations/single-documents/${part(documentId)}`, { ...options, method: 'GET', expectedStatus: 200 });
  if (!isSingleDocument(view, documentId) || await sha256(view.document) !== view.contentDigest) {
    throw new Error('문서 내용과 해시가 맞지 않아 표시하지 않습니다.');
  }
  return view;
}

export class ChangedRequestError extends Error {
  constructor() { super('로그인하기 전에 본 요청과 내용이 다릅니다. 승인하지 않았습니다.'); }
}

/** An answer that is not the request from before the login ends the approval; only a failed read is tried again. */
function same<T>(check: () => T): T {
  try { return check(); } catch { throw new ChangedRequestError(); }
}

const bearer = (token: string): RequestOptions => ({ headers: { Authorization: `Bearer ${token}` } });

/** Reads the request with the approval's own token and refuses anything but the request and digest from before the login. */
export async function readConfirmation(tx: ApprovalTransaction, token: string): Promise<Confirmation> {
  const target = tx.target as Decidable;
  const options: RequestOptions = { ...bearer(token), method: 'GET', asksTime: true, expectedStatus: 200 };
  let content: ConfirmationContent;
  if (target.kind === 'run') {
    const raw = await apiClient<ApprovalReviewView>(
      `/v1/projects/${part(target.item.projectId ?? '')}/approvals/${part(target.item.id)}/review`, options);
    const review = same(() => checkApprovalReview(raw, { ...target.item, status: raw.approval.status }));
    content = { kind: 'run', review, changes: await fetchResumeChanges(review, bearer(token)) };
  } else if (target.kind === 'containment') {
    const approval = await apiClient<unknown>(`/v1/operations/containment-approvals/${part(target.approvalId)}`, options);
    if (!isContainmentApproval(approval) || approval.approvalId !== target.approvalId) throw new ChangedRequestError();
    content = { kind: 'containment', approval: approval as ContainmentApprovalView };
  } else if (target.kind === 'git') {
    const view = await apiClient<RemoteGitView>(`/v1/projects/${part(target.projectId)}/git/${part(target.operationId)}`, options);
    if (view.operationId !== target.operationId || view.projectId !== target.projectId ||
        view.proposal.operationId !== view.operationId || view.proposal.projectId !== view.projectId) throw new ChangedRequestError();
    content = { kind: 'git', view };
  } else {
    content = { kind: 'document', view: await fetchSingleDocument(target.documentId, options) };
  }
  return confirmed(tx, content);
}

function confirmed(tx: ApprovalTransaction, content: ConfirmationContent): Confirmation {
  const it = row(content);
  const digest = 'actionDigest' in it ? it.actionDigest : it.contentDigest;
  const facts = same(() => singleOperatorFacts(it));
  if (!facts || facts.requestId !== tx.requestId || digest !== tx.digest) throw new ChangedRequestError();
  return { content, facts, digest, expiresAt: it.expiresAt };
}

/** Asks for the one-use value of a request shown with this digest; an earlier one of the same operator ends with it. */
export async function startConfirmation(target: Decidable, requestId: string): Promise<ApprovalChallenge | SingleChallenge> {
  const answer = await apiClient<ApprovalChallenge | SingleChallenge>(challengePath(target), {
    method: 'POST', body: '{}',
  });
  if (answer?.requestId !== requestId || !answer.login || (target.kind === 'run' && (answer as ApprovalChallenge).approvalId !== target.item.id)) {
    throw new Error('서버가 준 승인 확인값이 이 요청의 것이 아닙니다.');
  }
  return answer;
}

/** The server takes the value inside the verified token; the one in the body only has to be the same. */
export async function approveConfirmed(tx: ApprovalTransaction, shown: Confirmation, token: string, idempotencyKey: string): Promise<void> {
  const target = tx.target as Decidable;
  const answer = await apiClient<unknown>(decisionPath(target), {
    ...bearer(token), method: 'POST', idempotencyKey,
    body: JSON.stringify({
      decision: 'approve', nonce: tx.nonce,
      ...(target.kind === 'run' ? { actionDigest: shown.digest } : { contentDigest: shown.digest }),
    }),
  });
  if (!isApproved(target, answer, tx, shown.digest)) throw new Error('승인 응답을 확인하지 못했습니다.');
}

/** The same test for what was read: a decision that the state of the request contradicts is no approval. */
export function readAsApproved(tx: ApprovalTransaction, shown: Confirmation): boolean {
  return isApproved(tx.target as Decidable, row(shown.content), tx, shown.digest);
}

/** Only the same thing with the same content, approved. An answer about anything else leaves the outcome open. */
function isApproved(target: Decidable, answer: unknown, tx: ApprovalTransaction, digest: string): boolean {
  const facts = singleOperatorFacts(answer as object);
  if (!facts || facts.requestId !== tx.requestId || facts.operatorDecision?.decision !== 'approve') return false;
  if (target.kind === 'run') {
    const it = answer as ApprovalView;
    return it.approvalId === target.item.id && it.projectId === target.item.projectId && it.runId === target.item.runId &&
      it.actionDigest === digest && ['approved', 'dispatched'].includes(it.status);
  }
  if ((answer as { contentDigest?: unknown }).contentDigest !== digest) return false;
  if (target.kind === 'containment') {
    return isContainmentApproval(answer) && answer.approvalId === target.approvalId && ['approved', 'consumed'].includes(answer.status);
  }
  if (target.kind === 'git') {
    const it = answer as RemoteGitView;
    return it.operationId === target.operationId && it.projectId === target.projectId && ['pending', 'dispatched', 'completed'].includes(it.phase);
  }
  return isSingleDocument(answer as SingleDocumentView, target.documentId);
}

/** Sorted keys, no spaces, no line end: the offline signing tool refuses the same JSON written in any other way. */
const canonicalJson = (value: unknown): string => JSON.stringify(value, (_key, it) =>
  it && typeof it === 'object' && !Array.isArray(it) ? Object.fromEntries(Object.keys(it).sort().map((key) => [key, it[key]])) : it);

/** The product's signed proof that an issuance plan was approved and used, as the text of the file to carry on. */
export async function fetchUseProof(view: SingleDocumentView): Promise<string> {
  const proof = await apiClient<{ receipt?: Record<string, unknown>; productSignature?: unknown }>(
    `/v1/operations/single-documents/${part(view.documentId)}/use-receipt`, { expectedStatus: 200 });
  if (!proof || Object.keys(proof).sort().join() !== 'productSignature,receipt' ||
      typeof proof.productSignature !== 'string' || !/^[A-Za-z0-9+/]{86}==$/.test(proof.productSignature) ||
      proof.receipt?.planSha256 !== view.contentDigest || proof.receipt?.requestId !== view.requestId) {
    throw new Error('받은 제품 증명이 이 문서의 것이 아니어서 저장하지 않았습니다.');
  }
  return canonicalJson(proof);
}

/** Refusing needs neither the wait nor the separate login. The server asks for a key where the request is a containment one. */
export async function rejectSingle(target: Exclude<Decidable, { kind: 'run' }>, contentDigest: string): Promise<unknown> {
  return apiClient<unknown>(decisionPath(target), {
    method: 'POST', body: JSON.stringify({ decision: 'reject', contentDigest }),
    idempotencyKey: `single_refuse_${target.kind === 'containment' ? target.approvalId : target.kind === 'git' ? target.operationId : target.documentId}`,
  });
}

/** The try-out of the login before one-person approval is switched on. It approves nothing. */
export async function startLoginCheck(): Promise<ApprovalLoginStart> {
  const start = await apiClient<ApprovalLoginStart>('/v1/operations/approval-login', { method: 'POST', body: '{}' });
  if (!start?.measurementId || !start.login) throw new Error('승인 로그인 확인 응답이 약속한 형식과 다릅니다.');
  return start;
}

export async function finishLoginCheck(measurementId: string, token: string): Promise<ApprovalLoginResult> {
  const result = await apiClient<ApprovalLoginResult>(`/v1/operations/approval-login/${part(measurementId)}/finish`, {
    ...bearer(token), method: 'POST', body: '{}',
  });
  if (result?.measurementId !== measurementId || result.clientId !== 'sv-approval' || typeof result.passed !== 'boolean' ||
      !Array.isArray(result.amr) || !(result.authTime === null || Number.isSafeInteger(result.authTime)) ||
      !/^[0-9a-f]{64}$/.test(result.resultSha256)) {
    throw new Error('승인 로그인 확인 결과가 약속한 형식과 다릅니다.');
  }
  return result;
}

/** Why the server refused, for the codes that only one-person approval has. Null for any other refusal. */
export function singleRefusal(error: unknown): string | null {
  const code = error instanceof ApiError ? error.problem.code : '';
  if (code === 'AUTH-0081') return '아직 기다리는 시간입니다. 남은 시간이 지난 뒤 다시 누르세요.';
  if (code === 'AUTH-0082') return '승인 로그인이 이 요청에 맞지 않거나 확인 시간이 지났습니다. 승인 로그인을 다시 하세요.';
  if (code === 'AUTH-0083') return '요청한 뒤 승인 방식이 바뀌어 이 요청은 쓸 수 없습니다. 새로 요청하세요.';
  return null;
}
