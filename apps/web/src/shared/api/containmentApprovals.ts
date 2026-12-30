import { apiClient } from './client';
import type {
  ContainmentApprovalView,
  ContainmentInput,
  ContainmentProposalInput,
  ContainmentResult,
  ContainmentView,
  OperatorQuarantineEvidence,
} from '../../../../../packages/contracts-ts/src';

export async function fetchContainmentControl(nodeId?: string): Promise<ContainmentView> {
  return apiClient<ContainmentView>(nodeId
    ? `/v1/nodes/${encodeURIComponent(nodeId)}/control`
    : '/v1/operations/kill-switch');
}

export async function proposeContainmentApproval(
  input: ContainmentProposalInput,
  idempotencyKey: string,
): Promise<ContainmentApprovalView> {
  return apiClient<ContainmentApprovalView>('/v1/operations/containment-approvals', {
    method: 'POST', expectedStatus: 201, idempotencyKey, body: JSON.stringify(input),
  });
}

export async function fetchContainmentApproval(approvalId: string): Promise<ContainmentApprovalView> {
  return apiClient<ContainmentApprovalView>(
    `/v1/operations/containment-approvals/${encodeURIComponent(approvalId)}`);
}

export async function decideContainmentApproval(
  approvalId: string,
  decision: 'approve' | 'reject',
  idempotencyKey: string,
): Promise<ContainmentApprovalView> {
  const base = `/v1/operations/containment-approvals/${encodeURIComponent(approvalId)}`;
  const challenge = await apiClient<{ nonce: string; contentDigest: string }>(`${base}/challenge`, {
    method: 'POST', expectedStatus: 200, body: JSON.stringify({}),
  });
  return apiClient<ContainmentApprovalView>(`${base}/decision`, {
    method: 'POST', expectedStatus: 200, idempotencyKey,
    body: JSON.stringify({ decision, contentDigest: challenge.contentDigest, nonce: challenge.nonce }),
  });
}

export async function executeContainmentApproval(
  approval: ContainmentApprovalView,
  idempotencyKey: string,
  quarantine?: OperatorQuarantineEvidence,
): Promise<ContainmentResult> {
  if (approval.status !== 'approved') throw new Error('두 사람의 승인이 완료되지 않았습니다.');
  const input: ContainmentInput = {
    expectedVersion: approval.expectedVersion, reasonCode: approval.reasonCode,
    approvalId: approval.approvalId, ...(quarantine ? { quarantine } : {}),
  };
  const global = approval.operation === 'kill' || approval.operation === 'clear';
  const path = global
    ? `/v1/operations/kill-switch${approval.operation === 'clear' ? '/clear' : ''}`
    : `/v1/nodes/${encodeURIComponent(approval.nodeId!)}/${approval.operation}`;
  return apiClient<ContainmentResult>(path, {
    method: 'POST', expectedStatus: approval.operation === 'clear' || approval.operation === 'resume' ? 200 : 202,
    idempotencyKey, body: JSON.stringify(input),
  });
}
