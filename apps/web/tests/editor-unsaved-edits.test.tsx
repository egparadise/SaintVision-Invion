import { suspendEdits, resumeEdits, forgetEdits } from '../src/features/editor/expiryDrafts';
// @vitest-environment happy-dom
import { createHash } from 'node:crypto';
import { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { ConnectedWorkspaceEditor } from '../src/features/editor/ConnectedWorkspaceEditor';
import { clearDrafts } from '../src/features/editor/editorDrafts';
import * as client from '../src/shared/api/client';
import { ResumeAlreadyPreparedError, workspaceProblem } from '../src/shared/api/workspaceProblem';

const hash = (text: string) => createHash('sha256').update(text).digest('hex');
const problem = (status: number, code: string) => new client.ApiError({
  type: 'about:blank', title: 'refused', status, code, category: 'test', detail: 'server detail',
  retryable: false, traceId: '0'.repeat(32), causeRef: null, evidenceId: null,
} as any);

const RUN = 'run_1';
const CHECKOUT = 'chk_1';

describe('unsaved edits in the workspace editor', () => {
  let container: HTMLDivElement;
  let root: Root;
  let server: Record<string, string>;
  let revision: number;
  let saves: any[];
  let respond: ((path: string, init?: any) => any) | null;

  const view = () => ({
    projectId: 'prj_1', runId: RUN, checkoutId: CHECKOUT, revision, sha256: hash(JSON.stringify(server)), readOnly: false,
    snapshot: {
      format: 'workspace-snapshot:1', workspaceId: 'wsp_1',
      files: Object.entries(server).map(([path, text]) => ({
        path, sha256: hash(text), sizeBytes: Buffer.byteLength(text), executable: false,
        dataBase64: Buffer.from(text).toString('base64'),
      })),
    },
  });

  beforeEach(() => {
    (globalThis as any).IS_REACT_ACT_ENVIRONMENT = true;
    clearDrafts();
    server = { 'a.txt': 'a1', 'b.txt': 'b1' };
    revision = 1;
    saves = [];
    respond = null;
    vi.spyOn(client, 'apiClient').mockImplementation(async (path: string, init?: any) => {
      const own = respond?.(path, init);
      if (own !== undefined) return own;
      if (path.endsWith(`/checkouts/${CHECKOUT}/files`)) {
        if (init?.method === 'POST') {
          const body = JSON.parse(init.body);
          saves.push(body);
          if (body.expectedRevision !== revision) throw problem(409, 'STORE-0021');
          for (const change of body.changes) server[change.path] = Buffer.from(change.dataBase64, 'base64').toString();
          revision += 1;
        }
        return view() as any;
      }
      return {} as any;
    });
    container = document.createElement('div');
    document.body.appendChild(container);
    root = createRoot(container);
  });

  afterEach(async () => {
    await act(async () => root.unmount());
    container.remove();
    clearDrafts();
    vi.restoreAllMocks();
  });

  const settle = () => act(async () => { await new Promise((r) => setTimeout(r, 20)); });
  const find = <T extends HTMLElement>(id: string) => container.querySelector<T>(`[data-testid="${id}"]`);
  const type = (element: HTMLInputElement | HTMLTextAreaElement, value: string) => act(async () => {
    Object.getOwnPropertyDescriptor(Object.getPrototypeOf(element), 'value')!.set!.call(element, value);
    element.dispatchEvent(new Event('input', { bubbles: true }));
    element.dispatchEvent(new Event('change', { bubbles: true }));
  });
  const mount = async () => {
    await act(async () => root.render(<ConnectedWorkspaceEditor projectId="prj_1" workspaceId="wsp_1" runId={RUN} />));
    await settle();
  };
  const open = async (checkout = CHECKOUT) => {
    await type(container.querySelector<HTMLInputElement>('input[placeholder="비우면 현재 차수에서 복원"]')!, checkout);
    await act(async () => container.querySelector('form')!.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true })));
    await settle();
  };
  const choose = (name: string) => act(async () => {
    const label = [...container.querySelectorAll('span')].find((e) => e.textContent!.replace(' (충돌)', '') === name)!;
    label.click();
  });
  const text = () => find<HTMLTextAreaElement>('workspace-buffer')!.value;
  const edit = (value: string) => type(find<HTMLTextAreaElement>('workspace-buffer')!, value);
  const click = async (id: string) => {
    await act(async () => find<HTMLButtonElement>(id)!.click());
    // A save digests the bytes off the main thread, so wait for its outcome instead of a fixed time.
    if (id === 'editor-save-btn') await vi.waitFor(async () => {
      await act(async () => {});
      expect(find('editor-save-success-notice') ?? find('editor-save-error-banner')).not.toBeNull();
    });
    await settle();
  };

  it('keeps the unsaved edit of another file when a save is followed by reopening the same checkout', async () => {
    await mount();
    await open();
    await edit('a2');
    await choose('b.txt');
    await edit('b2');
    await click('editor-save-btn');
    expect(server).toEqual({ 'a.txt': 'a1', 'b.txt': 'b2' });

    await open();
    await choose('a.txt');
    expect(text()).toBe('a2');
    expect(find('editor-conflict')).toBeNull();
    expect(container.textContent).toContain('저장하지 않은 편집 1개');

    await click('editor-save-btn');
    expect(server['a.txt']).toBe('a2');
  });

  it('lists each file as one button, tells which is open, and keeps the edit when another is opened', async () => {
    await mount();
    await open();
    const rows = () => [...container.querySelectorAll('button')].filter((e) => /^[ab]\.txt/.test(e.textContent!));
    const current = () => rows().map((e) => e.getAttribute('aria-current'));
    expect(rows()).toHaveLength(2);
    expect(rows().every((e) => e.type === 'button' && e.tabIndex === 0 && !e.querySelector('button, a, input, [tabindex]'))).toBe(true);
    expect(current()).toEqual(['true', null]);
    await edit('a2');
    await act(async () => rows()[1].click());
    expect(current()).toEqual([null, 'true']);
    expect(text()).toBe('b1');
    await act(async () => rows()[0].click());
    expect(text()).toBe('a2');
    expect(saves).toHaveLength(0);
  });

  it('keeps the edit when the editor is left and opened again', async () => {
    await mount();
    await open();
    await edit('a2');
    await act(async () => root.render(<p>another screen</p>));
    await mount();
    await open();
    expect(text()).toBe('a2');
  });

  it('requires fresh permission and preserves the pre-expiry conflict on a changed server file', async () => {
    await mount();
    await open();
    await edit('mine');
    suspendEdits('account');
    await act(async () => root.render(<p>login</p>));
    server['a.txt'] = 'theirs';
    revision++;
    respond = path => path.endsWith('/permission') ? { projectId: 'prj_1', canRequest: true } : undefined;
    await resumeEdits('account');
    await mount();
    await open();
    expect(text()).toBe('mine');
    expect(find('editor-conflict')?.getAttribute('role')).toBe('alert');
    expect(find<HTMLButtonElement>('editor-save-btn')!.disabled).toBe(true);
    expect(saves).toHaveLength(0);
    await click('conflict-discard');
    expect(text()).toBe('theirs');
    forgetEdits();
  });

  it('reports a file the server changed meanwhile and does not write over it', async () => {
    await mount();
    await open();
    await edit('mine');
    server['a.txt'] = 'theirs';
    revision += 1;

    // Before reopening, the server refuses the stale save and the edit stays.
    await click('editor-save-btn');
    expect(find('editor-save-error-banner')?.textContent).toContain('(STORE-0021)');
    expect(text()).toBe('mine');

    await open();
    expect(text()).toBe('mine');
    expect(find('editor-conflict')?.getAttribute('role')).toBe('alert');
    expect(find('editor-conflict')?.textContent).toContain('a.txt');
    expect(find<HTMLButtonElement>('editor-save-btn')!.disabled).toBe(true);
    expect(saves).toHaveLength(1);
    expect(server['a.txt']).toBe('theirs');

    // Reopening again must not quietly settle it.
    await open();
    expect(find('editor-conflict')).not.toBeNull();

    await click('conflict-keep-mine');
    expect(find('editor-conflict')).toBeNull();
    await click('editor-save-btn');
    expect(server['a.txt']).toBe('mine');
  });

  it('takes the server text only when the person discards the edit', async () => {
    await mount();
    await open();
    await edit('mine');
    server['a.txt'] = 'theirs';
    revision += 1;
    await open();
    await click('conflict-discard');
    expect(text()).toBe('theirs');
    await open();
    expect(text()).toBe('theirs');
    expect(find('editor-conflict')).toBeNull();
  });

  it('shows the edit of a file the server no longer has', async () => {
    await mount();
    await open();
    await edit('mine');
    delete server['a.txt'];
    revision += 1;
    await open();
    await choose('a.txt');
    expect(text()).toBe('mine');
    expect(find('editor-conflict')?.textContent).toContain('더 이상 없습니다');
    expect(find('conflict-keep-mine')).toBeNull();
    await click('conflict-discard');
    expect(text()).toBe('b1');
  });

  it('warns before the page closes only while something is unsaved', async () => {
    const leaves = () => !window.dispatchEvent(new Event('beforeunload', { cancelable: true }));
    await mount();
    await open();
    expect(leaves()).toBe(false);
    await edit('a2');
    expect(leaves()).toBe(true);
    await edit('a1');
    expect(leaves()).toBe(false);
  });

  it('opens the checkout the current attempt already has instead of making another', async () => {
    const asked: string[] = [];
    respond = (path) => {
      asked.push(path);
      return path.endsWith('/resumptions/current')
        ? { runId: RUN, attempt: 2, version: 3, sourceResumeId: null, preparedResumeId: null, checkoutId: CHECKOUT } : undefined;
    };
    await mount();
    await open('');
    expect(text()).toBe('a1');
    expect(find('workspace-origin')?.textContent).toContain('실행 2차');
    expect(asked.some((path) => path.includes('/restores/'))).toBe(false);
    // The number stays in the form; opening it again is still the same attempt.
    await open(CHECKOUT);
    expect(find('workspace-origin')?.textContent).toContain('실행 2차');
  });

  it('opens the other person’s checkout when both open the attempt at once', async () => {
    let taken: string | null = null;
    let restores = 0;
    respond = (path) => {
      if (path.endsWith('/resumptions/current')) {
        return { runId: RUN, attempt: 1, version: 3, sourceResumeId: null, preparedResumeId: null, checkoutId: taken };
      }
      if (path.includes('/checkouts/') && path.includes('/restores/')) { taken = CHECKOUT; throw problem(409, 'GRAPH-0003'); }
      if (path.includes('/restores/')) { restores += 1; return {}; }
      if (path.includes('/start')) return { run: { runId: RUN }, workload: { workspaceId: 'wsp_1', workspaceStart: { stepId: 's1' } } };
      return undefined;
    };
    await mount();
    await open('');
    expect(find('workspace-open-error')?.textContent).toBeUndefined();
    expect(text()).toBe('a1');
    expect(restores).toBe(1);

    // A refusal with no checkout to share stays a refusal.
    taken = null;
    respond = (path) => {
      if (path.endsWith('/resumptions/current')) return { runId: RUN, attempt: 1, version: 3, preparedResumeId: null, checkoutId: null };
      if (path.includes('/start')) return { run: { runId: RUN }, workload: { workspaceId: 'wsp_1', workspaceStart: { stepId: 's1' } } };
      if (path.includes('/restores/')) throw problem(409, 'GRAPH-0003');
      return undefined;
    };
    await open('');
    expect(find('workspace-open-error')?.textContent).toContain('(GRAPH-0003)');
  });

  it('says why a checkout did not open', async () => {
    await mount();
    respond = () => { throw problem(403, 'AUTH-0030'); };
    await open();
    expect(find('workspace-open-error')?.textContent).toBe('이 프로젝트의 작업을 볼 권한이나 바꿀 권한이 없습니다. (AUTH-0030)');

    respond = (path) => path.endsWith('/resumptions/current')
      ? { runId: RUN, attempt: 1, version: 3, sourceResumeId: null, preparedResumeId: 'res_1' } : undefined;
    await open('');
    expect(find('workspace-open-error')?.textContent).toContain('이미 준비된 재개가 있어');

    respond = () => { throw problem(404, 'STORE-0022'); };
    await open();
    expect(find('workspace-open-error')?.textContent).toContain('(STORE-0022)');
  });
});

describe('workspaceProblem', () => {
  it('separates permission, an already prepared resume and other refusals', () => {
    const say = (error: unknown) => workspaceProblem(error, 'otherwise');
    expect(say(problem(401, 'AUTH-0001'))).toBe('로그인이 만료되었습니다. 다시 로그인하세요. (AUTH-0001)');
    expect(say(problem(403, 'IDEM-0001'))).toContain('권한이 없습니다');
    expect(say(problem(409, 'IDEM-0001'))).toBe(`${say(new ResumeAlreadyPreparedError())} (IDEM-0001)`);
    expect(say(problem(409, 'LEASE-0003'))).toContain('기기 자원');
    expect(say(problem(500, 'NEW-0001'))).toBe('otherwise (NEW-0001)');
    expect(say(new Error('network'))).toBe('otherwise');
  });
});
