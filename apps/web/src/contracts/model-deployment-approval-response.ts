/* Generated from contracts/model-deployment-approval-response.schema.json. Do not edit by hand. */

export interface ModelDeploymentApprovalResponse {
  purpose: 'model-deployment-v1';
  tenantId: string;
  projectId: string;
  modelId: string;
  modelVersionId: string;
  version: string;
  contentSha256: string;
  environment: 'lab' | 'pilot' | 'staging';
  approvalId: string;
  recoveryEpoch: string;
  expiresAt: string;
  approvalDigest: string;
  serverTime: string;
  voteCount: number;
  isRequester: boolean;
  hasVoted: boolean;
  remainingMs: number;
}
