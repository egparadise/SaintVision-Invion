// @vitest-environment happy-dom
import { createHash } from 'node:crypto';
import { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { ConnectedWorkspaceEditor } from '../src/features/editor/ConnectedWorkspaceEditor';
import { clearDrafts } from '../src/features/editor/editorDrafts';
import * as client from '../src/shared/api/client';

const hash = (text: string) => createHash('sha256').update(text).digest('hex');
const problem = (status: number, code: string) => new client.ApiError({
  type: 'about:blank', title: 'refused', status, code, category: 'test', detail: 'server detail',
  retryable: false, traceId: '0'.repeat(32), causeRef: null, evidenceId: null,
} as any);

const RUN = 'run_1';
const CHECKOUT = 'chk_1';

// Opening a checkout again keeps the old text on the screen until the server's answer is in and drawn.
describe('what is done before the answer of a checkout opened again is on the screen', () => {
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
    server = { 'a.txt': 'a1' };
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

  const buffer = () => find<HTMLTextAreaElement>('workspace-buffer')!;
  const otherSaves = (value: string) => { server['a.txt'] = value; revision += 1; };
  const conflict = () => find('editor-conflict');
  const savable = () => !find<HTMLButtonElement>('editor-save-btn')!.disabled;
  /** Press "open" and hold the answer: taken from the server now or only when it is let go. */
  const openLate = async (readNow = false) => {
    let letGo!: () => void;
    const held = new Promise<void>((done) => { letGo = done; });
    const now = readNow ? view() : null;
    respond = (_path, init) => (init?.method === 'POST' ? undefined : held.then(() => now ?? view()));
    await act(async () => container.querySelector('form')!.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true })));
    return async () => { respond = null; letGo(); await settle(); };
  };
  /** Do this right after the answer has been taken in, where a real key or click can fall too. */
  const rightBehind = (work: () => void) => {
    const real = globalThis.atob;
    let once = true;
    vi.spyOn(globalThis, 'atob').mockImplementation((text) => {
      if (once) { once = false; queueMicrotask(() => queueMicrotask(work)); }
      return real(text);
    });
  };
  const key = (value: string) => {
    const area = buffer();
    Object.getOwnPropertyDescriptor(Object.getPrototypeOf(area), 'value')!.set!.call(area, value);
    area.dispatchEvent(new Event('input', { bubbles: true }));
  };

  it('keeps what is typed while the answer is out, and asks before it replaces the other save', async () => {
    await mount(); await open();
    otherSaves('theirs');
    const answer = await openLate();
    await edit('a1 mine');
    await answer();
    expect(buffer().value).toBe('a1 mine');
    expect(conflict()).not.toBeNull();
    expect(savable()).toBe(false);
  });

  it('is refused when it saves while the answer is out', async () => {
    await mount(); await open();
    otherSaves('theirs');
    const answer = await openLate();
    await edit('a1 mine');
    await click('editor-save-btn');
    expect(server['a.txt']).toBe('theirs');
    await answer();
    expect(buffer().value).toBe('a1 mine');
    expect(conflict()).not.toBeNull();
  });

  it('never puts the old text over the answer when a key falls right behind it', async () => {
    await mount(); await open();
    otherSaves('theirs');
    const answer = await openLate();
    rightBehind(() => key(buffer().value + ' mine'));
    await answer();
    expect(buffer().value).toBe('theirs mine');
    await click('editor-save-btn');
    expect(server['a.txt']).toBe('theirs mine');
  });

  it('asks when that key takes an unsaved edit back to the old text', async () => {
    await mount(); await open();
    await edit('a1 mine');
    otherSaves('theirs');
    const answer = await openLate();
    rightBehind(() => key('a1'));
    await answer();
    expect(buffer().value).toBe('a1');
    expect(conflict()).not.toBeNull();
    expect(savable()).toBe(false);
  });

  it.each(['conflict-keep-mine', 'conflict-discard'])('shows the newest save before %s can be pressed for it', async (button) => {
    await mount(); await open();
    await edit('a1 mine');
    otherSaves('theirs');
    await open();
    expect(conflict()).not.toBeNull();
    otherSaves('theirs again');
    const answer = await openLate();
    let shown = '';
    rightBehind(() => { shown = container.textContent!; find<HTMLButtonElement>(button)!.click(); });
    await answer();
    expect(shown).toContain('ETag: ' + hash('theirs again').slice(0, 16));
    expect(buffer().value).toBe(button === 'conflict-discard' ? 'theirs again' : 'a1 mine');
  });

  it('keeps showing my save when an answer from before it comes later', async () => {
    await mount(); await open();
    const answer = await openLate(true);
    await edit('a1 mine');
    await click('editor-save-btn');
    expect(server['a.txt']).toBe('a1 mine');
    await answer();
    expect(buffer().value).toBe('a1 mine');
    await edit('a1 mine 2');
    await click('editor-save-btn');
    expect(server['a.txt']).toBe('a1 mine 2');
  });

  it('goes on without a question when nobody else has saved', async () => {
    await mount(); await open();
    const answer = await openLate();
    await edit('a1 mine');
    rightBehind(() => key('a1 mine too'));
    await answer();
    expect(buffer().value).toBe('a1 mine too');
    expect(conflict()).toBeNull();
    await click('editor-save-btn');
    expect(server['a.txt']).toBe('a1 mine too');
  });

  const delayedPost = async () => {
    let release!: () => void;
    const wait = new Promise<void>(done => { release = done; });
    respond = (path, init) => {
      if (init?.method !== 'POST') return undefined;
      const req = JSON.parse(init.body);
      saves.push(req);
      expect(req.expectedRevision).toBe(1);
      server['a.txt'] = Buffer.from(req.changes[0].dataBase64, 'base64').toString();
      revision++;
      const result = view();
      return wait.then(() => result);
    };
    await act(async () => find<HTMLButtonElement>('editor-save-btn')!.click());
    await vi.waitFor(() => expect(revision).toBe(2));
    return async () => { respond=null; release(); await settle(); };
  };
  it('saves from the newest version when the answer to an older save comes after it', async () => {
    await mount(); await open(); await edit('mine');
    const release=await delayedPost();
    otherSaves('theirs3'); await open();
    expect(conflict()).not.toBeNull();
    await click('conflict-discard');
    expect(text()).toBe('theirs3');
    await release(); expect(text()).toBe('theirs3');
    await edit('theirs3 edited'); await click('editor-save-btn');
    expect(saves.at(-1).expectedRevision).toBe(3);
    expect(server['a.txt']).toBe('theirs3 edited');
  });
  it('keeps the edit and the conflict when the answer to an older save comes after a newer read', async () => {
    await mount(); await open(); await edit('mine');
    const release=await delayedPost(); otherSaves('theirs3'); await open();
    expect(conflict()).not.toBeNull(); await release(); await open();
    expect(text()).toBe('mine'); expect(conflict()).not.toBeNull();
  });
  it('keeps what is typed between the save and its answer', async () => {
    await mount(); await open(); await edit('mine');
    const release=await delayedPost(); await edit('mine newer'); await release(); await open();
    expect(text()).toBe('mine newer'); expect(conflict()).toBeNull();
  });
  it('keeps what is typed after a save when an answer from before it comes', async () => {
    await mount(); await open(); const release=await openLate(true);
    await edit('mine'); await click('editor-save-btn'); await edit('newer'); await release();
    expect(text()).toBe('newer'); await click('editor-save-btn'); expect(server['a.txt']).toBe('newer');
  });

  it('keeps the same text typed again after the server text was taken', async () => {
    await mount(); await open(); await edit('mine');
    const release=await delayedPost(); otherSaves('theirs3'); await open();
    await click('conflict-discard'); expect(text()).toBe('theirs3');
    await edit('mine'); expect(text()).toBe('mine');
    await release(); await open(); expect(text()).toBe('mine');
  });

  // My save (version 2) and one read are both on their way. The read was made before my save, after it, or after someone
  // else's save on top of it (version 3); the answers come in either order; the person types at any of three moments.
  const rows = ['read first', 'save first'].flatMap((order) => ['before my save', 'after my save', 'after theirs'].flatMap((read) => [
    [order, read, 'never', ''],
    ...['before both answers', 'between them', 'after both'].flatMap((moment) =>
      ['mine newer', 'mine', 'a1'].map((typed) => [order, read, moment, typed])),
  ]));
  it.each(rows)('loses no text: %s, read %s, typed %s %s', async (order, read, moment, typed) => {
    await mount(); await open(); await edit('mine');
    let readAnswer: (() => void) | undefined, saveAnswer: (() => void) | undefined;
    const answers = (method: string) => (method === 'POST' ? saveAnswer : readAnswer);
    respond = (_path, init) => {
      if (init?.method === 'POST') {
        server['a.txt'] = Buffer.from(JSON.parse(init.body).changes[0].dataBase64, 'base64').toString();
        revision += 1;
      }
      const now = view();
      return new Promise((done) => { if (init?.method === 'POST') saveAnswer = () => done(now); else readAnswer = () => done(now); });
    };
    const press = () => act(async () => container.querySelector('form')!.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true })));
    const save = async () => {
      await act(async () => find<HTMLButtonElement>('editor-save-btn')!.click());
      await vi.waitFor(() => expect(saveAnswer).toBeDefined());
    };
    if (read === 'before my save') { await press(); await save(); } else {
      await save();
      if (read === 'after theirs') otherSaves('theirs');
      await press();
    }
    const comes = async (method: string) => { await act(async () => answers(method)!()); await settle(); };
    const types = async (now: string) => { if (moment === now && buffer().value !== typed) await edit(typed); };
    await types('before both answers');
    await comes(order === 'read first' ? 'GET' : 'POST');
    await types('between them');
    await comes(order === 'read first' ? 'POST' : 'GET');

    // Text that is on the server as mine gives way to theirs; every other text stays and asks.
    const early = moment === 'before both answers' || moment === 'between them';
    const theirs = read === 'after theirs';
    const unsaved = order === 'read first' || (early && typed !== 'mine');
    const before = theirs && !unsaved ? 'theirs' : early ? typed : 'mine';
    expect(buffer().value).toBe(before);
    expect(conflict() !== null).toBe(theirs && unsaved);
    await types('after both');
    const last = moment === 'after both' ? typed : before;
    expect(buffer().value).toBe(last);
    expect(find<HTMLButtonElement>('editor-save-btn')!.textContent).toBe('파일 저장');

    respond = null;
    await open();
    expect(buffer().value).toBe(last);
    expect(conflict() !== null).toBe(theirs && unsaved);
    expect(savable()).toBe(!(theirs && unsaved) && last !== server['a.txt']);
    if (savable()) await click('editor-save-btn');
    expect(server['a.txt']).toBe(theirs && unsaved ? 'theirs' : last);
  });

  it.each([['read first', ''], ['read first', 'mine newer'], ['refusal first', ''], ['refusal first', 'mine newer']])(
    'keeps the edit when the save is refused: %s %s', async (order, typed) => {
      await mount(); await open(); await edit('mine');
      otherSaves('theirs');
      let refuse!: () => void, readAnswer!: () => void;
      let asked = false;
      respond = (_path, init) => {
        const now = view();
        if (init?.method !== 'POST') return new Promise((done) => { readAnswer = () => done(now); });
        asked = true;
        return new Promise((_, fail) => { refuse = () => fail(problem(409, 'GRAPH-0003')); });
      };
      await act(async () => find<HTMLButtonElement>('editor-save-btn')!.click());
      await vi.waitFor(() => expect(asked).toBe(true));
      await act(async () => container.querySelector('form')!.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true })));
      if (typed) await edit(typed);
      await act(async () => (order === 'read first' ? readAnswer : refuse)()); await settle();
      await act(async () => (order === 'read first' ? refuse : readAnswer)()); await settle();
      respond = null;
      await open();
      expect(buffer().value).toBe(typed || 'mine');
      expect(conflict()).not.toBeNull();
      expect(server['a.txt']).toBe('theirs');
    });
});
