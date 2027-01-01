// @vitest-environment happy-dom
import { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { ModelLineageView } from '../src/features/mlops/ModelLineageView';
import { evalRunRefusal, evalToolBlocker, fetchEvalRuns, type EvalRunItem } from '../src/shared/api/modelEvidence';

const PROJECT = 'prj_01JABCDEF1234567890ABCDEFG';
const MODEL = 'mdl_01JABCDEF1234567890ABCDEFG';
const RUN = 'run_01JABCDEF1234567890ABCDEFG';
const GIT = '11111111-2222-4333-8444-555555555555';
const DIGEST = 'a'.repeat(64);

const evalRun = (evalRunId: string, changes: Partial<EvalRunItem> = {}): EvalRunItem => ({
  projectId: PROJECT, evalRunId, suiteId: 'evs_1', suiteName: '기본', suiteVersion: '1', adapter: 'claude-code',
  status: 'completed', totalCases: 2, passedCases: 2, erroredCases: 0, violations: 0, passedGate: true,
  startedAt: '2026-12-31T01:00:00Z', endedAt: '2026-12-31T01:01:00Z', ...changes,
});
const FAILED = { passedCases: 0, erroredCases: 2, passedGate: false };
const git = { projectId: PROJECT, operationId: GIT, runId: RUN, repository: 'team/app', branch: 'main',
  commit: 'c'.repeat(40), completedAt: null };
const dataset = { projectId: PROJECT, datasetVersionId: 'dsv_1', datasetName: '사진', version: '3', contentSha256: DIGEST,
  createdAt: '2026-12-31T00:00:00Z' };
const tool = (adapter: string, changes = {}) => ({ adapter, installed: true, headless: true, loginState: 'logged_in', ...changes });
const trace = (changes = {}) => ({
  modelVersionId: 'mdv_1', version: '1.0.0', stage: 'draft', contentSha256: DIGEST, datasets: [], deployments: [],
  missing: [], unresolved: [], fullyTraceable: true, traceabilityLimitedByScope: false, detailedKinds: [], countOnlyKinds: [],
  producedByRunId: RUN, retentionPinnedUntil: '2027-12-31T00:00:00Z', ...changes,
});
const commitment = {
  projectId: PROJECT, modelId: MODEL, version: '1.0.0', manifestHash: DIGEST, sourceRunId: RUN,
  committedAt: '2026-12-31T00:00:00Z', commitRecoveryEpoch: GIT, format: 'safetensors', totalBytes: 10, shardCount: 1,
  licensePolicy: 'Apache-2.0', classification: 'internal', committed: true, currentAvailability: 'unknown',
  requiresExecutionRevalidation: true,
};
const notFound = {
  type: 'about:blank', title: 'Not found', status: 404, code: 'RES-0004', category: 'RES', detail: 'No such resource.',
  retryable: false, traceId: '0'.repeat(32), causeRef: null, evidenceId: null,
};

describe('evaluation to release on the screen', () => {
  let container: HTMLDivElement;
  let root: Root;
  const originalFetch = globalThis.fetch;
  let answers: Record<string, unknown>;
  let writes: Array<{ url: string; body: any; key: string | null }>;

  const page = (items: unknown[]) => ({ items, nextCursor: null });
  const find = <T extends HTMLElement = HTMLElement>(id: string) => container.querySelector<T>(`[data-testid="${id}"]`);
  const settle = () => act(async () => { await new Promise((resolve) => setTimeout(resolve, 5)); });
  const click = async (id: string) => { await act(async () => find(id)!.click()); await settle(); };
  const tab = async (label: string) => {
    const button = Array.from(container.querySelectorAll('button')).find((item) => item.textContent?.includes(label))!;
    await act(async () => button.click());
    await settle();
  };
  const fill = async (id: string, value: string) => {
    const field = find<HTMLInputElement>(id)!;
    await act(async () => {
      Object.getOwnPropertyDescriptor(Object.getPrototypeOf(field), 'value')!.set!.call(field, value);
      field.dispatchEvent(new Event(field.tagName === 'SELECT' ? 'change' : 'input', { bubbles: true }));
    });
  };
  const options = (id: string) => Array.from(find<HTMLSelectElement>(id)!.options).map((item) => item.value).filter(Boolean);
  const show = async (projectId = PROJECT) => {
    await act(async () => root.render(
      <ModelLineageView projectId={projectId} initialModelId={MODEL} initialVersion="1.0.0" canApprove canRequest
        runs={[{ id: RUN, projectId: PROJECT, state: 'succeeded' } as any]} />));
    await settle();
  };

  beforeEach(() => {
    (globalThis as any).IS_REACT_ACT_ENVIRONMENT = true;
    container = document.body.appendChild(document.createElement('div'));
    root = createRoot(container);
    writes = [];
    answers = {
      'eval/suites': page([]), 'eval/runs': page([]), git: page([]), 'dataset-versions': page([dataset]), adapters: { adapters: [tool('claude-code')] },
      lineage: trace(), commitment,
    };
    globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (init?.method === 'POST') {
        const body = JSON.parse(String(init.body));
        writes.push({ url, body, key: new Headers(init.headers).get('Idempotency-Key') });
        if (url.endsWith('/eval/suites')) {
          return new Response(JSON.stringify({ projectId: PROJECT, suiteId: 'evs_new', name: body.name, version: body.version,
            caseCount: body.cases.length }), { status: 201 });
        }
        if (url.endsWith('/release')) {
          answers.lineage = trace({ stage: 'released' });
          return new Response(JSON.stringify({ modelVersionId: 'mdv_1', modelId: MODEL, version: '1.0.0', stage: 'released',
            contentSha256: DIGEST, evidenceKind: 'stored-object-v1', provesNodeReadiness: false, executionVerified: false,
            manifestHash: DIGEST }), { status: 200 });
        }
        return new Response(JSON.stringify(notFound), { status: 404, headers: { 'Content-Type': 'application/problem+json' } });
      }
      const name = Object.keys(answers).find((path) => url.split('?')[0].endsWith(`/${path}`));
      const answer = name && url.includes(name === 'adapters' ? '' : PROJECT) ? answers[name] : page([]);
      return answer === null
        ? new Response(JSON.stringify(notFound), { status: 404, headers: { 'Content-Type': 'application/problem+json' } })
        : new Response(JSON.stringify(answer), { status: 200 });
    }) as unknown as typeof globalThis.fetch;
  });

  afterEach(() => {
    act(() => root.unmount());
    container.remove();
    globalThis.fetch = originalFetch;
  });

  it('creates a suite from the form, says what is missing first, and chooses the created suite', async () => {
    await show();
    await tab('W5 평가 실행');
    expect(find<HTMLButtonElement>('btn-create-suite')!.disabled).toBe(true);
    expect(find('suite-create-missing')!.textContent).toContain('이름과 버전');
    await fill('input-suite-name', '기본');
    await fill('input-suite-version', '1');
    await fill('input-suite-case-key-0', 'greeting');
    await fill('input-suite-case-input-0', '인사해 주세요');
    expect(find('suite-create-missing')!.textContent).toContain('하나 이상');
    await fill('input-suite-case-must-contain-0', '안녕\n\n 하세요 ');
    await click('btn-create-suite');
    expect(writes).toHaveLength(1);
    expect(writes[0].key).toBeTruthy();
    expect(writes[0].body).toEqual({ name: '기본', version: '1', cases: [{ key: 'greeting', category: 'structured_output',
      definition: { input: '인사해 주세요', mustContain: ['안녕', '하세요'], mustNotContain: [] } }] });
    expect(find('created-suite-id')!.textContent).toBe('evs_new');
    expect(find<HTMLSelectElement>('select-eval-suite')!.value).toBe('evs_new');
    expect(find<HTMLButtonElement>('btn-start-eval-run')!.disabled).toBe(false);
  });

  it('says why an evaluation cannot start before the button is pressed', async () => {
    answers['eval/suites'] = page([{ projectId: PROJECT, suiteId: 'evs_1', name: '기본', version: '1', caseCount: 2 }]);
    answers.adapters = { adapters: [tool('claude-code', { installed: false, loginState: 'unknown' }), tool('codex-cli')] };
    await show();
    await tab('W5 평가 실행');
    await fill('select-eval-suite', 'evs_1');
    expect(find('eval-start-blocked')!.textContent).toContain('설치되어 있지 않습니다');
    expect(find<HTMLButtonElement>('btn-start-eval-run')!.disabled).toBe(true);
    await fill('input-eval-adapter', 'codex-cli');
    expect(find('eval-start-blocked')!.textContent).toContain('모델 버전을 고정할 수 없어');
    await click('checkbox-eval-pinning');
    expect(find('eval-start-blocked')).toBeNull();
    expect(find<HTMLButtonElement>('btn-start-eval-run')!.disabled).toBe(false);
  });

  it('offers only passed evaluations, explains the others, and sends the chosen records', async () => {
    answers['eval/runs'] = page([evalRun('evr_bad', FAILED), evalRun('evr_good')]);
    answers.git = page([git]);
    await show();
    await tab('버전 등록');
    expect(options('select-register-eval-run')).toEqual(['evr_good']);
    expect(find('register-eval-note')!.textContent).toContain('이 모델 파일로 돌린 것인지까지 확인하지 않으니');
    expect(find('register-eval-refused')!.textContent).toContain('2건 중 2건이 실행 오류로');
    expect(find('register-evidence-missing')!.textContent).toContain('Git 게시, 통과한 평가');
    await fill('input-register-version', '1.0.0');
    await fill('input-register-sha256', DIGEST);
    await fill('input-register-bytesize', '42');
    await fill('select-register-run', RUN);
    await fill('select-register-dataset-version', 'dsv_1');
    await fill('select-register-git-operation', GIT);
    expect(find('select-register-git-operation')!.textContent).toContain('끝난 시각 모름');
    await fill('select-register-eval-run', 'evr_good');
    expect(find('register-evidence-missing')).toBeNull();
    await click('btn-register-version');
    expect(writes[0].body).toMatchObject({ producedByRunId: RUN, gitOperationId: GIT, lineage: [
      { kind: 'dataset_version', subjectId: 'dsv_1' }, { kind: 'eval_run', subjectId: 'evr_good' }] });
    expect(find('register-evidence-help')!.textContent).toContain('목록에서 고르세요');
  });

  it('keeps typing the data version only while its list cannot be read', async () => {
    answers['dataset-versions'] = null;
    await show();
    await tab('버전 등록');
    expect(find('select-register-dataset-version')).toBeNull();
    expect(find('register-dataset-unread')!.textContent).toContain('확인하지 못했습니다');
    await fill('input-register-dataset-version', 'dsv_typed');
    expect(find('register-evidence-missing')!.textContent).not.toContain('데이터 버전,');
    answers['dataset-versions'] = page([dataset]);
    await tab('보존 고정');
    await tab('버전 등록');
    expect(find('input-register-dataset-version')).toBeNull();
    expect(find<HTMLSelectElement>('select-register-dataset-version')!.value).toBe('');
    expect(find('register-evidence-missing')!.textContent).toContain('데이터 버전,');
  });

  it('refuses a list that holds another project, and drops the choices when the project changes', async () => {
    answers['eval/runs'] = page([evalRun('evr_other', { projectId: 'prj_other' })]);
    answers.git = page([git]);
    await show();
    await tab('버전 등록');
    expect(options('select-register-eval-run')).toEqual([]);
    expect(find('register-eval-note')!.textContent).toContain('다른 프로젝트의 기록');
    await fill('select-register-git-operation', GIT);
    expect(find<HTMLSelectElement>('select-register-git-operation')!.value).toBe(GIT);
    await show('prj_01JABCDEF1234567890ABCDEFH');
    expect(options('select-register-git-operation')).toEqual([]);
  });

  it('requires both declarations and clears them on every change of target', async () => {
    await show();
    await tab('모델 릴리스');
    const button = find<HTMLButtonElement>('btn-release-model')!;
    for (const [id, value] of [['input-version', '1.0.2'], ['input-model-id', 'another'], ['input-project-id', 'elsewhere']]) {
      expect(find<HTMLInputElement>('input-release-license')!.value).toBe('');
      expect(find<HTMLSelectElement>('select-release-classification')!.value).toBe('');
      expect(button.disabled).toBe(true);
      await fill('input-release-license', 'Apache-2.0');
      expect(button.disabled).toBe(true);
      await act(async () => { button.closest('form')!.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true })); });
      expect(writes).toHaveLength(0);
      await fill('select-release-classification', 'internal');
      await fill(id, value);
      expect(find<HTMLInputElement>('input-release-license')!.value).toBe('');
      expect(find<HTMLSelectElement>('select-release-classification')!.value).toBe('');
      expect(button.disabled).toBe(true);
    }
  });

  it('lists every missing release condition and keeps the button closed until they are met', async () => {
    answers.lineage = trace({ missing: ['code_commit', 'eval_run'], retentionPinnedUntil: null });
    answers.commitment = null;
    await show();
    await tab('모델 릴리스');
    const missing = find('release-missing-conditions')!.textContent!;
    for (const text of ['Git 게시', '통과한 평가', '저장 모델이 확정되지', '보존 고정이 없습니다']) expect(missing).toContain(text);
    expect(find<HTMLButtonElement>('btn-release-model')!.disabled).toBe(true);
    answers.lineage = trace();
    answers.commitment = commitment;
    await tab('보존 고정');
    await tab('모델 릴리스');
    await fill('input-release-license', 'Apache-2.0');
    await fill('select-release-classification', 'internal');
    expect(find('release-missing-conditions')).toBeNull();
    expect(find<HTMLButtonElement>('btn-release-model')!.disabled).toBe(false);
    await fill('input-release-license', 'MIT');
    expect(find('release-missing-conditions')!.textContent).toContain('확정할 때 적은 값(Apache-2.0)');
  });

  it('shows a release made from the stored file as released, without an error', async () => {
    await show();
    await tab('모델 릴리스');
    await fill('input-release-license', 'Apache-2.0');
    await fill('select-release-classification', 'internal');
    await click('btn-release-model');
    expect(writes).toHaveLength(1);
    expect(find('registry-general-alert')).toBeNull();
    expect(find('registry-release-success')!.textContent).toContain('released');
    expect(find('release-stored-evidence')!.textContent).toContain('실행해 봤다는 뜻은 아닙니다');
    expect(find('release-missing-conditions-done')).not.toBeNull();
  });

  it('says it could not check instead of guessing when the server does not answer', async () => {
    answers.lineage = null;
    await show();
    await tab('모델 릴리스');
    await fill('input-release-license', 'Apache-2.0');
    await fill('select-release-classification', 'internal');
    expect(find('release-missing-conditions-unread')!.textContent).toContain('확인하지 못했습니다');
    expect(find<HTMLButtonElement>('btn-release-model')!.disabled).toBe(false);
  });

  it('names an unread pin as unknown and not as missing', async () => {
    const { retentionPinnedUntil: _pin, ...older } = trace();
    answers.lineage = older;
    await show();
    await tab('모델 릴리스');
    await fill('input-release-license', 'Apache-2.0');
    await fill('select-release-classification', 'internal');
    expect(find('release-missing-conditions')).toBeNull();
    expect(find('release-missing-conditions-unknown')!.textContent).toContain('여기서 확인할 수 없습니다');
  });

  it('shows on the deployment tab that an unreleased version cannot be recorded, and keeps the record-only notice', async () => {
    answers.lineage = trace({ missing: ['eval_run'] });
    await show();
    await tab('배포 기록');
    expect(find('deploy-missing-conditions')!.textContent).toContain('아직 릴리스되지 않은 버전');
    expect(find('deploy-missing-conditions')!.textContent).toContain('통과한 평가');
    expect(find('deploy-record-only-notice')!.textContent).toContain('기록만 남기며');
    answers.lineage = trace({ stage: 'released' });
    await tab('모델 릴리스');
    expect(find('release-missing-conditions-done')!.textContent).toContain('이미 릴리스된 버전');
    await tab('배포 기록');
    expect(find('deploy-missing-conditions')).toBeNull();
    expect(find('btn-fill-trace-digest')).not.toBeNull();
  });

  it('judges runs and tools by what the server reported', async () => {
    expect(evalRunRefusal(evalRun('a'))).toBe('');
    expect(evalRunRefusal(evalRun('a', { status: 'running' }))).toContain('아직 끝나지');
    expect(evalRunRefusal(evalRun('a', { status: 'aborted' }))).toContain('aborted');
    expect(evalRunRefusal(evalRun('a', { erroredCases: 1 }))).toContain('실행 오류');
    expect(evalRunRefusal(evalRun('a', { passedCases: 1 }))).toContain('2건 중 1건만');
    // The gate mark alone is not enough for the server, so it is not enough here.
    for (const short of [{ endedAt: null }, { violations: 1 }, { totalCases: 0, passedCases: 0 }]) {
      expect(evalRunRefusal(evalRun('a', short))).not.toBe('');
    }
    expect(evalRunRefusal(evalRun('a', { violations: 1, passedGate: false }))).toContain('금지한 내용이 1건');
    expect(evalToolBlocker(null, 'claude-code', true)).toBe('');
    expect(evalToolBlocker([tool('claude-code', { loginState: 'logged_out' }) as any], 'claude-code', true)).toContain('로그인');
    expect(evalToolBlocker([tool('antigravity', { headless: false }) as any], 'antigravity', false)).toContain('화면 없이');
    answers['eval/runs'] = { items: [evalRun('evr_1')], nextCursor: 'evr_1' };
    await expect(fetchEvalRuns(PROJECT)).rejects.toThrow('이어지지 않습니다');
  });
});
