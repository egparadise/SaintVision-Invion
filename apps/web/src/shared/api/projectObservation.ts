import type { ProjectItem, WorkspaceStatusName } from '@/contracts/types';
import type { ProjectListResponse } from '@/contracts/project-list-response';
import type { ProjectWorkspacesResponse, WorkspaceSummaryResponse } from '@/contracts/project-workspaces-response';
import { ApiError, apiClient } from './client';
import { generateIdempotencyKey } from './modelRegistryObservation';

export type ProjectWorkspace = WorkspaceSummaryResponse;

export const PROJECT_CODE_REGEX = /^[a-z][a-z0-9-]{1,62}[a-z0-9]$/;

const VALID_WORKSPACE_STATUSES = new Set<WorkspaceStatusName>([
  'provisioning',
  'ready',
  'suspended',
  'deleting',
  'deleted',
]);

export interface ProjectCreateInput {
  code: string;
  displayName: string;
}

export interface ProjectCreateResponse {
  projectId: string;
  code: string;
  displayName: string;
  status: string;
  memberCount: number;
  createdAt: string;
  kernelLinked?: boolean;
  kernelEnabled?: boolean;
  kernelNote?: string | null;
}

export interface WorkspaceStatusUpdateResponse {
  workspaceId: string;
  status: WorkspaceStatusName;
  allowedNext: WorkspaceStatusName[];
}

function isWorkspaceStatusName(value: unknown): value is WorkspaceStatusName {
  return typeof value === 'string' && VALID_WORKSPACE_STATUSES.has(value as WorkspaceStatusName);
}

export function formatProjectWorkspaceProblem(err: unknown, fallback: string): string {
  if (err instanceof ApiError) {
    const { code, detail, title } = err.problem;
    if (code === 'AUTH-PROJECT-SCOPE') {
      return `[AUTH-PROJECT-SCOPE] 권한이 없습니다. ${detail || title}`;
    }
    if (code === 'VAL-SCHEMA') {
      return `[VAL-SCHEMA] 입력 형식이 올바르지 않습니다. ${detail || title}`;
    }
    if (code === 'SYS-0003' || code === 'STORE-0001') {
      return `[${code}] 저장소가 아직 준비되지 않았거나 확인에 실패했습니다. ${detail || title}`;
    }
    if (code === 'RES-0004') {
      return `[RES-0004] 요청한 대상을 찾을 수 없습니다. ${detail || title}`;
    }
    return code ? `[${code}] ${detail || title || fallback}` : detail || title || fallback;
  }
  if (err instanceof Error && err.message) {
    return err.message;
  }
  return fallback;
}

export async function fetchProjects(options?: { signal?: AbortSignal }): Promise<ProjectItem[]> {
  const page = options
    ? await apiClient<ProjectListResponse>('/v1/projects', options)
    : await apiClient<ProjectListResponse>('/v1/projects');
  if (!Array.isArray(page.projects) || page.count !== page.projects.length) {
    throw new Error('프로젝트 응답 형식 불일치');
  }
  return page.projects.map((p) => {
    if (
      !p.projectId ||
      !p.displayName ||
      !p.createdAt ||
      typeof p.kernelLinked !== 'boolean' ||
      typeof p.kernelEnabled !== 'boolean'
    ) {
      throw new Error('프로젝트 응답 필드 누락');
    }
    return {
      id: p.projectId,
      name: p.displayName,
      createdAt: p.createdAt,
      kernelLinked: p.kernelLinked,
      kernelEnabled: p.kernelEnabled,
      canApprove: typeof p.canApprove === 'boolean' ? p.canApprove : false,
      canRequest: typeof p.canRequest === 'boolean' ? p.canRequest : false,
      roleCode: typeof p.roleCode === 'string' ? p.roleCode : undefined,
    };
  });
}

export async function createProject(
  input: ProjectCreateInput,
  options?: { idempotencyKey?: string; signal?: AbortSignal }
): Promise<ProjectCreateResponse> {
  const code = input.code.trim();
  const displayName = input.displayName.trim();
  if (!PROJECT_CODE_REGEX.test(code)) {
    throw new Error('프로젝트 코드는 영소문자로 시작하며 영소문자·숫자·하이픈만 포함한 3~64자여야 합니다.');
  }
  if (displayName.length < 1 || displayName.length > 200) {
    throw new Error('프로젝트 이름은 1~200자여야 합니다.');
  }
  const key = options?.idempotencyKey || generateIdempotencyKey('prj');
  const body = await apiClient<ProjectCreateResponse>('/v1/projects', {
    method: 'POST',
    body: JSON.stringify({ code, displayName }),
    idempotencyKey: key,
    signal: options?.signal,
  });
  if (
    !body ||
    typeof body !== 'object' ||
    typeof body.projectId !== 'string' ||
    body.projectId.length === 0 ||
    typeof body.code !== 'string' ||
    body.code !== code ||
    typeof body.displayName !== 'string' ||
    body.displayName !== displayName ||
    typeof body.status !== 'string' ||
    typeof body.memberCount !== 'number' ||
    !Number.isInteger(body.memberCount) ||
    body.memberCount < 0 ||
    typeof body.createdAt !== 'string' ||
    body.createdAt.length === 0 ||
    (body.kernelLinked !== undefined && typeof body.kernelLinked !== 'boolean') ||
    (body.kernelEnabled !== undefined && typeof body.kernelEnabled !== 'boolean')
  ) {
    throw new Error('프로젝트 생성 응답 계약 불일치');
  }
  return body;
}

export async function fetchProjectWorkspaces(
  projectId: string,
  options?: { signal?: AbortSignal }
): Promise<ProjectWorkspace[]> {
  const url = `/v1/projects/${encodeURIComponent(projectId)}/workspaces`;
  const page = options
    ? await apiClient<ProjectWorkspacesResponse>(url, options)
    : await apiClient<ProjectWorkspacesResponse>(url);
  if (
    page.projectId !== projectId ||
    !Array.isArray(page.workspaces) ||
    page.workspaces.some((w) => w.projectId !== projectId || !w.workspaceId)
  ) {
    throw new Error('Workspace 프로젝트 응답 불일치');
  }
  return page.workspaces;
}

export async function createProjectWorkspace(
  projectId: string,
  name: string,
  options?: { idempotencyKey?: string; signal?: AbortSignal }
): Promise<WorkspaceSummaryResponse> {
  const trimmedName = name.trim();
  if (trimmedName.length < 2 || trimmedName.length > 128) {
    throw new Error('작업공간 명칭은 2~128자여야 합니다.');
  }
  const key = options?.idempotencyKey || generateIdempotencyKey('wsp');
  const body = await apiClient<WorkspaceSummaryResponse>(
    `/v1/projects/${encodeURIComponent(projectId)}/workspaces`,
    {
      method: 'POST',
      body: JSON.stringify({ name: trimmedName }),
      idempotencyKey: key,
      signal: options?.signal,
    }
  );
  if (
    !body ||
    !body.workspaceId ||
    body.projectId !== projectId ||
    body.name !== trimmedName ||
    !isWorkspaceStatusName(body.status) ||
    !Array.isArray(body.allowedNext)
  ) {
    throw new Error('Workspace 생성 응답 불일치');
  }
  return body;
}

export async function setWorkspaceReady(
  workspaceId: string,
  options?: { idempotencyKey?: string; signal?: AbortSignal }
): Promise<WorkspaceStatusUpdateResponse> {
  if (!workspaceId.trim()) {
    throw new Error('작업공간 ID를 확인하세요.');
  }
  const key = options?.idempotencyKey || generateIdempotencyKey('wsprdy');
  const body = await apiClient<WorkspaceStatusUpdateResponse>(
    `/v1/workspaces/${encodeURIComponent(workspaceId)}/status`,
    {
      method: 'PUT',
      body: JSON.stringify({ status: 'ready' }),
      idempotencyKey: key,
      signal: options?.signal,
    }
  );
  if (
    !body ||
    body.workspaceId !== workspaceId ||
    !isWorkspaceStatusName(body.status) ||
    !Array.isArray(body.allowedNext) ||
    !body.allowedNext.every(isWorkspaceStatusName)
  ) {
    throw new Error('Workspace 상태 전환 응답 계약 불일치');
  }
  return body;
}
