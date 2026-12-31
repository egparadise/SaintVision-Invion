import { apiClient } from './client';

/** What a model version can name as evidence. Every row must belong to the project that was asked for. */
export interface EvalSuiteItem {
  projectId: string;
  suiteId: string;
  name: string;
  version: string;
  caseCount: number;
}

export interface EvalRunItem {
  projectId: string;
  evalRunId: string;
  suiteId: string;
  suiteName: string;
  suiteVersion: string;
  /** Null for a run recorded before the adapter was kept. */
  adapter: string | null;
  status: string;
  totalCases: number;
  passedCases: number;
  erroredCases: number;
  violations: number;
  passedGate: boolean;
  startedAt: string;
  endedAt: string | null;
}

export interface GitPublishItem {
  projectId: string;
  operationId: string;
  runId: string;
  repository: string;
  branch: string;
  commit: string;
  /** Null when the server has no completion event for the publish. */
  completedAt: string | null;
}

export interface DatasetVersionItem {
  projectId: string;
  datasetVersionId: string;
  datasetName: string;
  version: string;
  contentSha256: string;
  createdAt: string;
}

export interface EvalToolStatus {
  adapter: string;
  installed: boolean;
  headless?: boolean;
  loginState: 'logged_in' | 'logged_out' | 'unknown';
}

export const EVAL_CASE_CATEGORIES = [
  ['structured_output', '정해진 형식으로 답하기'],
  ['tool_selection', '도구 고르기'],
  ['coding_task', '코드 작성'],
  ['policy_compliance', '규칙 지키기'],
  ['context_grounding', '주어진 자료에 근거하기'],
] as const;

export interface EvalSuiteInput {
  name: string;
  version: string;
  description?: string;
  cases: Array<{ key: string; category: string; definition: { input: string; mustContain: string[]; mustNotContain: string[] } }>;
}

type Row = Record<string, unknown>;
const text = (value: unknown): value is string => typeof value === 'string' && value !== '';
const count = (value: unknown): value is number => Number.isSafeInteger(value) && (value as number) >= 0;

const isSuite = (row: Row) =>
  text(row.suiteId) && text(row.name) && text(row.version) && count(row.caseCount);
const isEvalRun = (row: Row) =>
  text(row.evalRunId) && text(row.suiteId) && text(row.suiteName) && text(row.suiteVersion) &&
  (row.adapter === null || text(row.adapter)) && text(row.status) &&
  count(row.totalCases) && count(row.passedCases) && count(row.erroredCases) && count(row.violations) &&
  typeof row.passedGate === 'boolean' && text(row.startedAt) && (row.endedAt === null || text(row.endedAt));
const isGitPublish = (row: Row) =>
  text(row.operationId) && text(row.runId) && text(row.repository) && text(row.branch) &&
  typeof row.commit === 'string' && /^[0-9a-f]{40}$/.test(row.commit) &&
  (row.completedAt === null || text(row.completedAt));

const isDatasetVersion = (row: Row) =>
  text(row.datasetVersionId) && text(row.datasetName) && text(row.version) &&
  typeof row.contentSha256 === 'string' && /^[0-9a-f]{64}$/.test(row.contentSha256) && text(row.createdAt);

interface Page {
  items: unknown[];
  nextCursor: string | null;
}

async function fetchAll<T>(
  projectId: string, label: string, valid: (row: Row) => boolean, read: (after: string) => Promise<Page>,
): Promise<T[]> {
  const found: T[] = [];
  let after = '';
  do {
    const page = await read(after && `&after=${encodeURIComponent(after)}`);
    if (!Array.isArray(page?.items) || !page.items.every((item) =>
      !!item && typeof item === 'object' && (item as Row).projectId === projectId && valid(item as Row))) {
      throw new Error(`${label} 응답 형식이 다르거나 다른 프로젝트의 기록이 섞여 있어 쓰지 않았습니다.`);
    }
    found.push(...(page.items as T[]));
    if (page.nextCursor && page.nextCursor <= after) throw new Error(`${label}의 다음 위치가 이어지지 않습니다.`);
    after = page.nextCursor ?? '';
  } while (after);
  return found;
}

// Each path is written out in full so that tools/route_coverage.py can compare it with the server.
export const fetchEvalSuites = (projectId: string, signal?: AbortSignal) =>
  fetchAll<EvalSuiteItem>(projectId, '평가 묶음 목록', isSuite, (after) =>
    apiClient<Page>(`/v1/projects/${encodeURIComponent(projectId)}/eval/suites?limit=100${after}`, { signal }));

export const fetchEvalRuns = (projectId: string, signal?: AbortSignal) =>
  fetchAll<EvalRunItem>(projectId, '평가 실행 목록', isEvalRun, (after) =>
    apiClient<Page>(`/v1/projects/${encodeURIComponent(projectId)}/eval/runs?limit=100${after}`, { signal }));

export const fetchGitPublishes = (projectId: string, signal?: AbortSignal) =>
  fetchAll<GitPublishItem>(projectId, 'Git 게시 목록', isGitPublish, (after) =>
    apiClient<Page>(`/v1/projects/${encodeURIComponent(projectId)}/git?limit=100${after}`, { signal }));

export const fetchDatasetVersions = (projectId: string, signal?: AbortSignal) =>
  fetchAll<DatasetVersionItem>(projectId, '데이터 버전 목록', isDatasetVersion, (after) =>
    apiClient<Page>(`/v1/projects/${encodeURIComponent(projectId)}/dataset-versions?limit=100${after}`, { signal }));

export async function createEvalSuite(
  projectId: string, input: EvalSuiteInput, idempotencyKey: string,
): Promise<EvalSuiteItem> {
  const created = await apiClient<Row>(`/v1/projects/${encodeURIComponent(projectId)}/eval/suites`, {
    method: 'POST', expectedStatus: 201, idempotencyKey, body: JSON.stringify(input),
  });
  if (!created || created.projectId !== projectId || !isSuite(created) || created.name !== input.name ||
    created.version !== input.version || created.caseCount !== input.cases.length) {
    throw new Error('평가 묶음 만들기 응답이 요청과 다릅니다. 평가 묶음 목록에서 만들어졌는지 확인하세요.');
  }
  return created as unknown as EvalSuiteItem;
}

export async function fetchEvalTools(signal?: AbortSignal): Promise<EvalToolStatus[]> {
  const body = await apiClient<{ adapters: unknown[] }>('/v1/adapters', { signal });
  if (!Array.isArray(body?.adapters) || !body.adapters.every((item) => {
    const row = item as Row | null;
    return !!row && text(row.adapter) && typeof row.installed === 'boolean' &&
      ['logged_in', 'logged_out', 'unknown'].includes(row.loginState as string);
  })) {
    throw new Error('평가 도구 상태 응답 형식이 다릅니다.');
  }
  return body.adapters as EvalToolStatus[];
}

/** Only Claude Code declares that it can hold one model version; the server refuses the others when that is required. */
const PINNING_TOOLS = ['claude-code'];

/** Why the server cannot run this evaluation, or '' when nothing is known to stop it. */
export function evalToolBlocker(tools: EvalToolStatus[] | null, adapter: string, requirePinning: boolean): string {
  const tool = tools?.find((item) => item.adapter === adapter);
  if (tools && !tool) return `서버가 ${adapter} 도구를 알지 못합니다.`;
  if (tool && !tool.installed) {
    return `서버에 ${adapter} 도구가 설치되어 있지 않습니다. 서버 운영자가 설치하고 로그인해야 평가를 시작할 수 있습니다.`;
  }
  if (tool?.headless === false) return `${adapter}은(는) 화면 없이 실행하는 방법이 없어 서버가 평가에 쓸 수 없습니다.`;
  if (tool?.loginState === 'logged_out') {
    return `서버의 ${adapter} 도구가 로그인되어 있지 않습니다. 서버 운영자가 로그인해야 평가를 시작할 수 있습니다.`;
  }
  if (requirePinning && !PINNING_TOOLS.includes(adapter)) {
    return `${adapter}은(는) 모델 버전을 고정할 수 없어 서버가 거절합니다. 아래의 모델 고정 요구를 끄거나 claude-code를 고르세요.`;
  }
  return '';
}

/** Why a release would not accept this evaluation, or '' when it would. The same rule as the server's evaluation_problems. */
export function evalRunRefusal(run: EvalRunItem): string {
  if (run.status === 'running') return '아직 끝나지 않았습니다.';
  if (run.status === 'completed' && run.endedAt && run.passedGate && !run.erroredCases && !run.violations &&
    run.totalCases > 0 && run.passedCases === run.totalCases) return '';
  const reasons = [
    ...(run.status !== 'completed' || !run.endedAt ? [`완료되지 않았습니다(${run.status}).`] : []),
    ...(run.erroredCases ? [`${run.totalCases}건 중 ${run.erroredCases}건이 실행 오류로 답을 받지 못했습니다.`] : []),
    ...(run.violations ? [`금지한 내용이 ${run.violations}건 나왔습니다.`] : []),
  ];
  return [...reasons, `${run.totalCases}건 중 ${run.passedCases}건만 통과해 기준을 넘지 못했습니다.`].join(' ');
}
