// @vitest-environment happy-dom
import { createHash } from 'node:crypto';
import { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { ConnectedWorkspaceEditor } from '../src/features/editor/ConnectedWorkspaceEditor';
import { GitCommitModal } from '../src/features/editor/GitCommitModal';
import { GitReview } from '../src/features/editor/GitReview';
import { clearDrafts } from '../src/features/editor/editorDrafts';
import * as client from '../src/shared/api/client';

const hash = (text: string) => createHash('sha256').update(text).digest('hex');
const problem = (status: number, code: string, detail: string) => new client.ApiError({
  type: 'about:blank', title: 'Request rejected', status, code, category: code.split('-')[0], detail,
  retryable: false, traceId: '0'.repeat(32), causeRef: null, evidenceId: null,
} as never);

let host: HTMLDivElement;
let root: Root;
const at = (id: string) => host.querySelector<HTMLElement>(`[data-testid="${id}"]`);
const settle = () => act(async () => { await new Promise((r) => setTimeout(r, 20)); });
const show = async (element: React.ReactNode) => { await act(async () => root.render(element)); await settle(); };
const type = (element: HTMLInputElement | HTMLTextAreaElement, value: string) => act(async () => {
  Object.getOwnPropertyDescriptor(Object.getPrototypeOf(element), 'value')!.set!.call(element, value);
  element.dispatchEvent(new Event('input', { bubbles: true }));
  element.dispatchEvent(new Event('change', { bubbles: true }));
});
const press = async (button: HTMLElement) => { await act(async () => button.click()); await settle(); };
const named = (label: string) => [...host.querySelectorAll('button')].find((b) => b.textContent === label)!;
const submit = async () => {
  await act(async () => host.querySelector('form')!.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true })));
  await settle();
};

beforeEach(() => {
  (globalThis as never as { IS_REACT_ACT_ENVIRONMENT: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  clearDrafts();
  sessionStorage.clear();
  host = document.body.appendChild(document.createElement('div'));
  root = createRoot(host);
});
afterEach(async () => {
  await act(async () => root.unmount());
  host.remove();
  clearDrafts();
  vi.restoreAllMocks();
});

describe('a save the server refuses', () => {
  const LOCKED = problem(409, 'GRAPH-0003', 'Workspace editing is stopped for approval');
  let refuse: client.ApiError | null;
  let cursor: () => unknown;
  let asked: number;
  let stored: string;
  const view = () => ({
    projectId: 'prj_1', runId: 'run_1', checkoutId: 'chk_1', revision: 1, sha256: hash(stored), readOnly: false,
    snapshot: { format: 'workspace-snapshot:1', workspaceId: 'wsp_1', files: [{
      path: 'a.txt', sha256: hash(stored), sizeBytes: stored.length, executable: false, dataBase64: btoa(stored) }] },
  });
  const now = (more: object) => ({ runId: 'run_1', attempt: 1, version: 3, sourceResumeId: null, preparedResumeId: null, editLock: null, ...more });

  beforeEach(() => {
    refuse = LOCKED;
    asked = 0;
    stored = 'a1';
    cursor = () => now({});
    vi.spyOn(client, 'apiClient').mockImplementation(async (path: string, init?: { method?: string; body?: unknown }) => {
      if (path.endsWith('/resumptions/current')) { asked += 1; return cursor() as never; }
      if (init?.method === 'POST') {
        if (refuse) throw refuse;
        stored = atob(JSON.parse(init.body as string).changes[0].dataBase64);
      }
      return view() as never;
    });
  });
  const open = async () => {
    await show(<ConnectedWorkspaceEditor projectId="prj_1" workspaceId="wsp_1" runId="run_1" />);
    await type(host.querySelector<HTMLInputElement>('input[placeholder="비우면 현재 차수에서 복원"]')!, 'chk_1');
    await submit();
  };
  const buffer = () => at('workspace-buffer') as HTMLTextAreaElement;
  const save = async () => {
    await open();
    await type(buffer(), 'mine');
    await press(at('editor-save-btn')!);
    expect(buffer().value).toBe('mine');
    return at('editor-save-error-banner')!.textContent!;
  };

  it.each([
    ['my own lock', () => now({ editLock: { lockId: 'l', checkoutId: 'chk_1' } }), ['내가 재개를 준비하며', '편집 잠금 풀기']],
    ['a prepared resume', () => now({ preparedResumeId: 'resume-7' }), ['준비된 재개 resume-7', '자원이 반납될 때까지 기다리세요']],
    ['a lock the server does not explain', () => now({}), ['다시 조회한 시점에 이 실행에서 내가 건 편집 잠금은 확인되지 않습니다', '서버가 알려 주지 않습니다', '다시 저장해 보고', '기다리세요']],
    ['a lock state that cannot be read', () => { throw new Error('offline'); }, ['확인하지 못했습니다']],
    ['a lock state of another Run', () => now({ runId: 'run_2', editLock: { lockId: 'l' } }), ['확인하지 못했습니다']],
  ])('names %s and never says the files changed', async (_name, state, words) => {
    cursor = state;
    const text = await save();
    for (const word of ['편집이 잠겨 있어', ...words, '편집한 내용은 이 화면에 그대로', '(GRAPH-0003)']) expect(text).toContain(word);
    expect(text).not.toContain('바뀌었습니다');
  });

  it.each(['File changed; reload before editing', 'Editor revision changed; reload before editing'])(
    'still says the checkout changed for: %s', async (detail) => {
      refuse = problem(409, 'GRAPH-0003', detail);
      const text = await save();
      expect(text).toContain('서버의 체크아웃이 그사이 바뀌었습니다. 편집은 그대로 있습니다. 체크아웃을 다시 열어 바뀐 내용을 확인하세요. (GRAPH-0003)');
      expect(text).not.toContain('잠겨');
      expect(asked).toBe(0);
    });

  it('does not call any other refusal a change or a lock', async () => {
    refuse = problem(409, 'LEASE-0003', 'Editing awaits physical resource release');
    const lease = await save();
    expect(lease).toContain('자원이 아직 반납되지');
    expect(lease).not.toMatch(/그사이 바뀌었습니다|잠겨/);
    refuse = problem(409, 'STORE-0022', 'Checkout files were replaced');
    await press(at('editor-save-btn')!);
    expect(at('editor-save-error-banner')!.textContent).toContain('서버가 알린 이유: Checkout files were replaced');
    expect(asked).toBe(0);
  });

  it('keeps the edit when the person leaves to release the lock, and saves it afterwards', async () => {
    await save();
    await show(<p>run screen</p>);
    refuse = null;
    await open();
    expect(buffer().value).toBe('mine');
    await press(at('editor-save-btn')!);
    expect(at('editor-save-error-banner')).toBeNull();
    expect(stored).toBe('mine');
  });
});

describe('a Git request without a result', () => {
  const view = (phase: string) => ({
    operationId: 'op_1', projectId: 'prj_1', runId: 'run_1', phase, contentDigest: 'd', expiresAt: 'later', requiredApprovals: 2,
    votes: [{ actorId: 'a', decision: 'approve' }, { actorId: 'b', decision: 'approve' }], result: null, snapshot: { files: [] },
    proposal: { operationId: 'op_1', projectId: 'prj_1', runId: 'run_1', requesterId: 'u', mode: 'push', repository: 'o/r',
      branch: 'b', commit: 'c'.repeat(40), checkoutId: 'chk_1', expectedRevision: 1, snapshotSha256: 's' },
  });
  let phase: string;
  let answer: () => unknown;
  const reopen = async () => {
    await show(<GitReview projectId="prj_1" />);
    await type(host.querySelector('input')!, 'op_1');
    await submit();
  };
  const alert = () => host.querySelector('[role="alert"]')!.textContent!;

  beforeEach(() => {
    phase = 'dispatched';
    vi.spyOn(client, 'apiClient').mockImplementation(async (_path: string, init?: { method?: string }) =>
      (init?.method === 'POST' ? answer() : view(phase)) as never);
  });

  it('says that a sent publication has no known result and gives no reason', async () => {
    phase = 'pending';
    answer = () => view('dispatched');
    await reopen();
    expect(at('git-unconfirmed')).toBeNull();
    await press(named('Git 제안 적용'));
    expect(at('git-unconfirmed')!.textContent).toMatch(/게시 절차를 시작했지만 결과를 확인하지 못했습니다.*알 수 없습니다.*이유는 서버가 알려 주지 않습니다/);
    expect(at('git-unconfirmed')!.textContent).not.toMatch(/권한|거절|보냈/);
    expect(at('git-result')).toBeNull();
  });

  it.each([
    ['not at the remote', problem(409, 'VERIFY-0024', 'Remote publication remains uncertain; manual reconciliation required'),
      /지금 커밋은 이 게시의 결과가 아닙니다.*거절했는지.*서버가 알려 주지 않습니다/, /권한|제안 번호/],
    ['no permission', problem(403, 'AUTH-0071', 'Verified current Git operator permission required'), /권한이 없습니다/, /원격 브랜치|알 수 없습니다/],
    ['no project permission', problem(403, 'AUTH-0030', 'Project permission unavailable'), /권한이 없습니다/, /원격 브랜치|알 수 없습니다/],
    ['expired, not a permission', problem(403, 'AUTH-0071', 'Git proposal expired, dispatched or superseded'), /만료됐거나/, /권한이 없습니다/],
    ['remote not read', problem(503, 'STORE-0024', 'Remote Git result requires observation; no automatic retry'),
      /답을 확인하지 못했습니다.*이유는 서버가 알려 주지 않습니다/, /권한|거절/],
    ['a check the server explains', problem(409, 'VERIFY-0024', 'Remote branch scope differs'), /서버가 알린 이유: Remote branch scope differs/, /권한|거절했/],
    ['approvals that no longer hold', problem(403, 'AUTH-0071', 'Current independent Git approvals required'),
      /유효한 독립 승인을 확인할 수 없습니다/, /권한|바뀌었/],
    ['a server failure, maybe after the remote write', problem(500, 'SYS-0001', 'Internal error'), /처리됐는지 알 수 없습니다.*다시 열어/, /마치지 못|처리하지 않|Internal/],
    ['an unavailable server', problem(503, 'STORE-0001', 'Database unavailable'), /처리됐는지 알 수 없습니다.*다시 열어/, /마치지 못|처리하지 않|Database/],
    ['an answer in an unexpected form', problem(403, 'NET-0403', '<html>proxy</html>'), /처리됐는지 알 수 없습니다.*다시 열어/, /권한|html/],
    ['no answer', new TypeError('Failed to fetch'), /처리됐는지 알 수 없습니다/, /권한|거절|fetch/],
  ])('tells apart: %s', async (_name, error, shown, never) => {
    answer = () => { throw error; };
    await reopen();
    await press(named('원격 Git 결과 확인'));
    expect(alert()).toMatch(shown);
    expect(alert()).not.toMatch(never);
  });

  it('says the same when a proposal is refused', async () => {
    const refusals = [problem(403, 'AUTH-0071', 'Verified current Git operator permission required'),
      problem(503, 'STORE-0024', 'Remote Git result requires observation; no automatic retry'), new Error('저장한 뒤 등록해 주세요.')];
    const shown: string[] = [];
    await show(<GitCommitModal files={[]} snapshotSha256={"0".repeat(64)} onCancel={() => {}} onCommit={async () => { throw refusals[shown.length]; }} />);
    await type(at('git-remote-alias-input') as HTMLInputElement, 'sample');
    await type(at('commit-base-input') as HTMLInputElement, 'a'.repeat(40));
    for (const _ of refusals) {
      await press(at('commit-submit-btn')!);
      shown.push(at('git-commit-error')!.textContent!);
    }
    expect(shown[0]).toContain('권한이 없습니다');
    expect(shown[1]).toContain('이유는 서버가 알려 주지 않습니다');
    expect(shown[2]).toBe('저장한 뒤 등록해 주세요.');
  });
});
