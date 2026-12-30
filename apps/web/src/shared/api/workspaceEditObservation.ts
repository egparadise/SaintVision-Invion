import { apiClient } from './client';
import type { WorkspaceEditView, WorkspaceSnapshotFile } from '@/contracts/types';
import type { InvFileItem } from '@/contracts/virtualFabric';

const HEX_64_REGEX = /^[0-9a-f]{64}$/i;

export async function fetchWorkspaceEditView(
  projectId: string,
  runId: string,
  checkoutId: string,
  signal?: AbortSignal
): Promise<WorkspaceEditView> {
  if (!projectId || !runId || !checkoutId) {
    throw new Error('프로젝트 ID, Run ID, Checkout ID를 확인하세요.');
  }

  const path = [projectId, runId, checkoutId].map(encodeURIComponent);
  const result = await apiClient<WorkspaceEditView>(
    `/v1/projects/${path[0]}/runs/${path[1]}/checkouts/${path[2]}/files`,
    { method: 'GET', signal }
  );

  if (
    !result ||
    result.checkoutId !== checkoutId ||
    typeof result.revision !== 'number' ||
    !HEX_64_REGEX.test(result.sha256) ||
    !result.snapshot ||
    result.snapshot.format !== 'workspace-snapshot:1' ||
    typeof result.snapshot.workspaceId !== 'string' ||
    !result.snapshot.workspaceId.trim() ||
    !Array.isArray(result.snapshot.files)
  ) {
    throw new Error('WorkspaceEditView 응답 계약 불일치');
  }

  for (const f of result.snapshot.files) {
    if (
      !f.path ||
      typeof f.executable !== 'boolean' ||
      !HEX_64_REGEX.test(f.sha256) ||
      typeof f.sizeBytes !== 'number' ||
      typeof f.dataBase64 !== 'string'
    ) {
      throw new Error('WorkspaceSnapshotFile 응답 계약 불일치');
    }
  }

  return result;
}

export interface WorkspaceFileChange {
  path: string;
  expectedSha256: string | null;
  dataBase64: string | null;
  executable: boolean;
}

export interface WorkspaceEditPayload {
  expectedRevision: number;
  expectedSha256: string;
  changes: WorkspaceFileChange[];
}

export async function saveWorkspaceEditView(
  projectId: string,
  runId: string,
  checkoutId: string,
  payload: WorkspaceEditPayload,
  signal?: AbortSignal
): Promise<WorkspaceEditView> {
  if (!projectId || !runId || !checkoutId) {
    throw new Error('프로젝트 ID, Run ID, Checkout ID를 확인하세요.');
  }

  const path = [projectId, runId, checkoutId].map(encodeURIComponent);
  const result = await apiClient<WorkspaceEditView>(
    `/v1/projects/${path[0]}/runs/${path[1]}/checkouts/${path[2]}/files`,
    {
      method: 'POST',
      idempotencyKey: crypto.randomUUID(),
      body: JSON.stringify(payload),
      signal,
    }
  );

  if (
    !result ||
    result.checkoutId !== checkoutId ||
    typeof result.revision !== 'number' ||
    !HEX_64_REGEX.test(result.sha256) ||
    !result.snapshot ||
    result.snapshot.format !== 'workspace-snapshot:1' ||
    typeof result.snapshot.workspaceId !== 'string' ||
    !result.snapshot.workspaceId.trim()
  ) {
    throw new Error('WorkspaceEditView 응답 계약 불일치');
  }

  return result;
}

export function mapWorkspaceFilesToInvItems(
  editView: WorkspaceEditView
): InvFileItem[] {
  const wsId = editView.snapshot?.workspaceId;
  if (!wsId || typeof wsId !== 'string' || !wsId.trim()) {
    throw new Error('WorkspaceSnapshot에 유효한 workspaceId가 누락되었습니다. (조용한 기본값 강등 금지)');
  }
  return editView.snapshot.files.map((f: WorkspaceSnapshotFile) => {
    let decodedContent: string | undefined;
    let decodeError: string | undefined;
    try {
      if (typeof globalThis.atob === 'function') {
        const bytes = Uint8Array.from(globalThis.atob(f.dataBase64), c => c.charCodeAt(0));
        decodedContent = new TextDecoder('utf-8', {fatal: true, ignoreBOM: true}).decode(bytes);
      } else {
        decodedContent = Buffer.from(f.dataBase64, 'base64').toString('utf8');
      }
    } catch (err: any) {
      decodedContent = undefined;
      decodeError = `Base64 디코딩 실패: ${err?.message || '인코딩 손상 또는 바이너리 데이터'}. 원본 바이트를 텍스트로 해석할 수 없습니다.`;
    }

    return {
      uri: `inv://workspaces/${wsId}/${f.path}`,
      namespace: 'workspaces',
      relativePath: f.path,
      name: f.path.split('/').pop() || f.path,
      type: 'file',
      sizeBytes: f.sizeBytes,
      version: String(editView.revision),
      contentHash: f.sha256,
      contentType: f.path.endsWith('.py') ? 'text/x-python' : 'text/plain',
      replicas: [],
      requiredReplicas: 1,
      isPinned: false,
      classification: 'internal',
      updatedAt: new Date().toISOString(),
      content: decodedContent,
      source: 'kernel-checkout',
      decodeError,
    };
  });
}
