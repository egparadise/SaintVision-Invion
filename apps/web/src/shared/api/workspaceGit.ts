import { apiClient } from './client';
import type { RemoteGitView } from '../../../../../packages/contracts-ts/src';

export async function proposeWorkspaceGit(input: {
  projectId: string;
  runId: string;
  checkoutId: string;
  alias: string;
  commit: string;
  expectedRevision: number;
  expectedSha256: string;
}): Promise<RemoteGitView> {
  if (!input.alias.trim() || !/^[0-9a-f]{40}$/.test(input.commit) ||
      !Number.isSafeInteger(input.expectedRevision) || input.expectedRevision < 0 ||
      !/^[0-9a-f]{64}$/.test(input.expectedSha256)) {
    throw new Error('원격 alias·40자 commit·현재 checkout revision과 SHA-256을 확인해 주세요.');
  }
  const result = await apiClient<RemoteGitView>(
    `/v1/projects/${encodeURIComponent(input.projectId)}/runs/${encodeURIComponent(input.runId)}/checkouts/${encodeURIComponent(input.checkoutId)}/git`, {
      method: 'POST', expectedStatus: 201,
      idempotencyKey: `git:${input.checkoutId}:${input.expectedRevision}:${input.alias}:${input.commit}`,
      body: JSON.stringify({
        alias: input.alias.trim(), mode: 'push', commit: input.commit,
        expectedRevision: input.expectedRevision, expectedSha256: input.expectedSha256,
      }),
    });
  if (!result.operationId || result.runId !== input.runId || result.proposal.checkoutId !== input.checkoutId) {
    throw new Error('서버 Git 제안 응답의 Run·checkout 범위가 요청과 다릅니다.');
  }
  return result;
}

export async function fetchWorkspaceGit(projectId: string, operationId: string): Promise<RemoteGitView> {
  return apiClient<RemoteGitView>(
    `/v1/projects/${encodeURIComponent(projectId)}/git/${encodeURIComponent(operationId)}`);
}

export async function voteWorkspaceGit(
  projectId: string,
  operationId: string,
  contentDigest: string,
  decision: 'approve' | 'reject',
): Promise<RemoteGitView> {
  return apiClient<RemoteGitView>(
    `/v1/projects/${encodeURIComponent(projectId)}/git/${encodeURIComponent(operationId)}/votes`, {
      method: 'POST', expectedStatus: 200,
      body: JSON.stringify({ contentDigest, decision }),
    });
}

export async function applyWorkspaceGit(projectId: string, operationId: string): Promise<RemoteGitView> {
  return apiClient<RemoteGitView>(
    `/v1/projects/${encodeURIComponent(projectId)}/git/${encodeURIComponent(operationId)}/apply`, {
      method: 'POST', expectedStatus: 200, body: JSON.stringify({}),
    });
}

export async function reconcileWorkspaceGit(projectId: string, operationId: string): Promise<RemoteGitView> {
  return apiClient<RemoteGitView>(
    `/v1/projects/${encodeURIComponent(projectId)}/git/${encodeURIComponent(operationId)}/reconcile`, {
      method: 'POST', expectedStatus: 200, body: JSON.stringify({}),
    });
}
