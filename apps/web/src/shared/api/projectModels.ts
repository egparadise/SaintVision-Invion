import { apiClient } from './client';

export interface ProjectModel {
  projectId: string;
  modelId: string;
  name: string;
  task: string | null;
  description: string | null;
  createdAt: string;
}

/** The server's own rule: the name becomes part of the inv:// address of every version. */
export const MODEL_NAME_PATTERN = /^[^@/\s\0]{1,128}$/u;

function isProjectModel(value: unknown, projectId: string): value is ProjectModel {
  if (!value || typeof value !== 'object') return false;
  const model = value as Record<string, unknown>;
  return model.projectId === projectId && typeof model.modelId === 'string' && model.modelId !== '' &&
    typeof model.name === 'string' && model.name !== '';
}

const modelsUrl = (projectId: string) => `/v1/projects/${encodeURIComponent(projectId)}/models`;

export async function createProjectModel(
  projectId: string, input: { name: string; task?: string; description?: string }, idempotencyKey: string,
): Promise<ProjectModel> {
  const created = await apiClient<unknown>(modelsUrl(projectId), {
    method: 'POST', expectedStatus: 201, idempotencyKey, body: JSON.stringify(input),
  });
  if (!isProjectModel(created, projectId) || created.name !== input.name) {
    throw new Error('모델 만들기 응답이 요청과 다릅니다. 모델 목록에서 만들어졌는지 확인하세요.');
  }
  return created;
}

export async function fetchProjectModels(projectId: string): Promise<ProjectModel[]> {
  const models: ProjectModel[] = [];
  let after = '';
  do {
    const page = await apiClient<{ items: unknown[]; nextCursor: string | null }>(
      `${modelsUrl(projectId)}?limit=100${after ? `&after=${encodeURIComponent(after)}` : ''}`);
    if (!Array.isArray(page?.items) || !page.items.every((item) => isProjectModel(item, projectId))) {
      throw new Error('모델 목록 응답 형식이 다릅니다.');
    }
    models.push(...(page.items as ProjectModel[]));
    if (page.nextCursor && page.nextCursor <= after) throw new Error('모델 목록의 다음 위치가 이어지지 않습니다.');
    after = page.nextCursor ?? '';
  } while (after);
  return models;
}
