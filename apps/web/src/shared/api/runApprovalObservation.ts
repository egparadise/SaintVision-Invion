import type { ApprovalItem, RunItem, RunState } from '@/contracts/types';
import type { ApprovalPage as KernelApprovalPage, ControlRunPage } from '@/contracts/kernel-observation';
import { apiClient } from './client';
const states: RunState[] = ['draft', 'validated', 'planned', 'awaiting_approval', 'scheduled',
  'running', 'verifying', 'recovering', 'succeeded', 'failed', 'cancelled'];
/** The server lists oldest first in pages, so the newest entries are on the last page. */
async function readAllPages<T>(
  url: string, options: { signal?: AbortSignal } | undefined, invalid: string,
): Promise<T[]> {
  type Page = { items: T[]; nextCursor: string | null };
  const items: T[] = [];
  const seen = new Set<string>();
  let next = url;
  for (;;) {
    const page = options ? await apiClient<Page>(next, options) : await apiClient<Page>(next);
    if (!Array.isArray(page.items) || (page.nextCursor !== null && typeof page.nextCursor !== 'string')) throw new Error(invalid);
    items.push(...page.items);
    if (!page.nextCursor) return items;
    if (seen.has(page.nextCursor)) throw new Error(invalid);
    seen.add(page.nextCursor);
    next = `${url}?limit=200&after=${encodeURIComponent(page.nextCursor)}`;
  }
}
export async function fetchObservedRuns(projectId: string, options?: { signal?: AbortSignal }): Promise<RunItem[]> {
  const url = `/v1/projects/${encodeURIComponent(projectId)}/runs`;
  const items = await readAllPages<ControlRunPage['items'][number]>(url, options, 'Run 응답 형식 불일치');
  return items.map(run => {
    if (run.projectId !== projectId || !run.runId || !states.includes(run.state) ||
        !Number.isSafeInteger(run.version) || run.version < 1 ||
        !Number.isSafeInteger(run.attempt) || run.attempt < 0 ||
        (run.createdAt !== undefined && !Number.isFinite(Date.parse(run.createdAt))) ||
        (run.retryOfRunId != null && !/^run_/.test(run.retryOfRunId))) throw new Error('Run 관측 계약 불일치');
    return { id: run.runId, projectId: run.projectId, state: run.state, version: run.version, attempt: run.attempt,
      createdAt: run.createdAt, retryOfRunId: run.retryOfRunId ?? undefined };
  });
}
export async function fetchObservedApprovals(projectId: string, options?: { signal?: AbortSignal }): Promise<ApprovalItem[]> {
  const url = `/v1/projects/${encodeURIComponent(projectId)}/approvals`;
  const items = await readAllPages<KernelApprovalPage['items'][number]>(url, options, '승인 응답 형식 불일치');
  return items.map(item => {
    if (item.projectId !== projectId || !item.approvalId || !item.runId || !item.requesterId ||
        !item.actionDigest || ![1, 2].includes(item.requiredApprovals) ||
        !['pending','approved','rejected','expired','dispatched'].includes(item.status) ||
        !Number.isFinite(Date.parse(item.expiresAt)) || !Number.isSafeInteger(item.runVersion) || item.runVersion < 1 ||
        (item.approvedBy !== undefined && (!Array.isArray(item.approvedBy) || item.approvedBy.some(id => !id))))
      throw new Error('승인 관측 계약 불일치');
    return { id: item.approvalId, projectId: item.projectId, runId: item.runId,
      requestedBy: item.requesterId, actionDigest: item.actionDigest, requiredApprovals: item.requiredApprovals,
      status: item.status, expiresAt: item.expiresAt, boundRunVersion: item.runVersion,
      policyReason: item.policyVersion,
      ...(item.approvedBy && { votesObserved: true, firstApprovedBy: item.approvedBy[0], secondApprovedBy: item.approvedBy[1] }) };
  });
}
