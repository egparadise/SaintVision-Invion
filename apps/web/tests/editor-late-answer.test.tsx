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
});
