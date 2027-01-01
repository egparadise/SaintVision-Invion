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

// A read and a save of the same files wait for each other, and neither can lock the editor for good.
describe('reading and saving a checkout never overlap', () => {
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
  const button = (id: string) => find<HTMLButtonElement>(id)!;
  const savable = () => !button('editor-save-btn').disabled;
  const opener = () => container.querySelector<HTMLButtonElement>('button[type="submit"]')!;
  const waits = () => find('workspace-waits')!.textContent;
  const submit = () => act(async () => container.querySelector('form')!.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true })));
  const key = (value: string) => {
    const area = buffer();
    Object.getOwnPropertyDescriptor(Object.getPrototypeOf(area), 'value')!.set!.call(area, value);
    area.dispatchEvent(new Event('input', { bubbles: true }));
  };

  /** From now on every request for the files waits. `asked` counts them; the returned functions end them. */
  let asked: { reads: number; saves: number };
  const hold = () => {
    asked = { reads: 0, saves: 0 };
    let end: ((how: (() => any)) => void) | undefined;
    respond = (path, init) => {
      if (!path.endsWith('/files')) return undefined;
      let now: any;
      if (init?.method === 'POST') {
        asked.saves += 1;
        const body = JSON.parse(init.body);
        if (body.expectedRevision === revision) {
          otherSaves(Buffer.from(body.changes[0].dataBase64, 'base64').toString());
          now = view();
        }
      } else { asked.reads += 1; now = view(); }
      return new Promise((done, fail) => {
        end = (how) => { try { done(how()); } catch (reason) { fail(reason); } };
        answer = () => end!(() => { if (!now) throw problem(409, 'GRAPH-0003'); return now; });
      });
    };
    let answer: () => void = () => { throw new Error('nothing was asked'); };
    return {
      answer: async () => { await act(async () => answer()); await settle(); },
      end: async (how: () => any) => { await act(async () => end!(how)); await settle(); },
      free: () => { respond = null; },
    };
  };
  const startSave = async () => {
    await act(async () => button('editor-save-btn').click());
    await vi.waitFor(() => expect(asked.saves).toBe(1));
  };
  const begin = async () => { await mount(); await open(); };
  /** The limits of the waiting are reached when the test says so. */
  const ownClock = () => {
    const real = globalThis.setTimeout;
    const limits: (() => void)[] = [];
    vi.spyOn(globalThis, 'setTimeout').mockImplementation(((work: () => void, ms?: number, ...rest: unknown[]) => {
      if ((ms ?? 0) < 10_000) return real(work, ms, ...rest);
      limits.push(work);
      return real(() => {}, 0);
    }) as typeof setTimeout);
    return async () => { expect(limits.length).toBeGreaterThan(0); await act(async () => limits.splice(0).forEach((end) => end())); await settle(); };
  };
  const unlocked = () => {
    expect(opener().disabled).toBe(false);
    expect(buffer().readOnly).toBe(false);
    expect(waits()).toBe('');
    expect(button('editor-save-btn').textContent).toBe('파일 저장');
  };

  it('changes, saves and chooses nothing while the files are read', async () => {
    await begin(); await edit('mine'); otherSaves('theirs'); await open();
    expect(conflict()).not.toBeNull();
    otherSaves('theirs again');
    const wire = hold();
    await submit();
    expect(buffer().readOnly).toBe(true);
    expect(waits()).toContain('고치거나 저장할 수 없습니다');
    for (const id of ['editor-save-btn', 'conflict-keep-mine', 'conflict-discard', 'git-propose']) expect(button(id).disabled).toBe(true);
    await edit('typed anyway');
    await submit();
    expect(buffer().value).toBe('mine');
    expect(asked).toEqual({ reads: 1, saves: 0 });
    await wire.answer();
    unlocked();
    expect(buffer().value).toBe('mine');
    expect(conflict()).not.toBeNull();
    await click('conflict-discard');
    expect(buffer().value).toBe('theirs again');
  });

  it.each(['a key', 'keep mine', 'take theirs'])('is still locked right behind the answer, before it is drawn: %s', async (what) => {
    await begin();
    if (what !== 'a key') { await edit('mine'); otherSaves('theirs'); await open(); }
    otherSaves('theirs again');
    const wire = hold();
    await submit();
    const real = globalThis.atob;
    let tried = false;
    vi.spyOn(globalThis, 'atob').mockImplementation((encoded) => {
      if (!tried) {
        tried = true;
        queueMicrotask(() => queueMicrotask(() => {
          if (what === 'a key') key('a1 and the old text');
          else button(what === 'keep mine' ? 'conflict-keep-mine' : 'conflict-discard').click();
        }));
      }
      return real(encoded);
    });
    await wire.answer();
    expect(tried).toBe(true);
    unlocked();
    expect(buffer().value).toBe(what === 'a key' ? 'theirs again' : 'mine');
    expect(conflict() !== null).toBe(what !== 'a key');
    expect(savable()).toBe(false);
  });

  it('reads nothing while a save is under way, and lets the person type on', async () => {
    await begin(); await edit('mine');
    const wire = hold();
    await startSave();
    expect(opener().disabled).toBe(true);
    expect(waits()).toContain('다시 열 수 없습니다');
    await submit();
    expect(asked).toEqual({ reads: 0, saves: 1 });
    expect(buffer().readOnly).toBe(false);
    await edit('mine newer');
    await act(async () => button('editor-save-btn').click());
    expect(asked.saves).toBe(1);
    await wire.answer();
    unlocked();
    expect(buffer().value).toBe('mine newer');
    expect(savable()).toBe(true);
  });

  // The eight orders found in review all needed a read during a save, or an edit during a read. What someone else
  // saves meanwhile, and what is typed: none of them can start, and the text is there afterwards.
  it.each([
    ['theirs3', ''], ['theirs3', 'mine'], ['theirs3', 'mine newer'], ['', 'mine newer'],
    ['theirs3', 'theirs3'], ['theirs3', 'theirs3 plus'], ['a1', 'theirs3'], ['', 'a1'],
  ])('starts no read during the save: someone saves "%s", "%s" is typed', async (theirs, typed) => {
    await begin(); await edit('mine');
    const wire = hold();
    await startSave();
    if (theirs) otherSaves(theirs);
    await submit();
    expect(asked.reads).toBe(0);
    if (typed && typed !== 'mine') await edit(typed);
    await wire.answer(); wire.free();
    unlocked();
    const unsaved = typed !== '' && typed !== 'mine';
    await open();
    expect(buffer().value).toBe(unsaved ? typed : theirs || 'mine');
    expect(conflict() !== null).toBe(unsaved && theirs !== '' && typed !== theirs);
    expect(savable()).toBe(unsaved && theirs === '');
    if (savable()) { await click('editor-save-btn'); expect(server['a.txt']).toBe(typed); }
    else expect(server['a.txt']).toBe(theirs || 'mine');
  });

  const network = () => { throw new TypeError('Failed to fetch'); };
  const refusal = (status: number) => () => { throw problem(status, 'TEST-0001'); };
  it.each<[string, (() => any) | null, 'stored' | 'refused' | 'unsure']>([
    ['is answered', null, 'stored'], ['meets a newer version', refusal(409), 'refused'], ['is not found', refusal(404), 'refused'],
    ['meets a server error', refusal(500), 'unsure'], ['loses the network', network, 'unsure'],
    ['gets another answer than it sent', () => ({ ...view(), snapshot: { ...view().snapshot, files: [] } }), 'unsure'],
    ['gets no answer in time', null, 'unsure'],
  ])('ends the lock and keeps the text when the save %s', async (name, how, outcome) => {
    for (const typed of ['mine', 'mine newer', 'a1']) {
      await act(async () => root.unmount()); root = createRoot(container);
      clearDrafts(); server = { 'a.txt': 'a1' }; revision = 1; respond = null;
      await begin(); await edit('mine');
      if (outcome === 'refused') otherSaves('theirs');
      const wire = hold();
      const limit = name.includes('in time') ? ownClock() : null;
      await startSave();
      if (typed !== 'mine') await edit(typed);
      expect(opener().disabled).toBe(true);
      if (how) await wire.end(how); else if (limit) await limit(); else await wire.answer();
      wire.free();
      await settle();
      unlocked();
      expect(buffer().value).toBe(typed);
      const said = find('editor-save-error-banner')?.textContent ?? '';
      expect(said === '').toBe(outcome === 'stored');
      expect(said.includes('저장됐는지 확인하지 못했습니다')).toBe(outcome === 'unsure');
      if (name.includes('in time')) await wire.answer(); // much too late: nothing changes any more
      expect(buffer().value).toBe(typed);
      await open();
      // Text put back to what the server had is no edit once the save is known not to have happened.
      const gone = outcome === 'refused' && typed === 'a1';
      expect(buffer().value).toBe(gone ? 'theirs' : typed);
      expect(buffer().readOnly).toBe(false);
      vi.mocked(globalThis.setTimeout).mockRestore?.();
    }
  });

  it('ends the lock when the permission is lost during the save', async () => {
    await begin(); await edit('mine');
    const wire = hold();
    await startSave();
    await edit('mine newer');
    await wire.end(refusal(403)); wire.free();
    expect(opener().disabled).toBe(false);
    expect(waits()).toBe('');
    expect(find('editor-save-error-banner')).not.toBeNull();
    // Without the permission nothing unsaved is kept; this is what the server has.
    await open();
    expect(buffer().value).toBe(server['a.txt']);
    expect(buffer().readOnly).toBe(false);
  });

  it.each(['read', 'save'])('offers no second save in the comparison while a %s is under way', async (way) => {
    const compare = () => [...container.querySelectorAll('button')].find((e) => e.textContent!.startsWith('변경 비교'))!;
    const keep = () => [...container.querySelectorAll('button')].find((e) => e.textContent!.includes('유지하고 저장'));
    await begin(); await edit('mine');
    await act(async () => compare().click());
    expect(keep()).toBeDefined();
    const wire = hold();
    await (way === 'read' ? submit() : startSave());
    expect(keep()).toBeUndefined();
    await wire.answer();
    expect(asked.saves).toBe(way === 'read' ? 0 : 1);
    expect(keep()).toBeDefined();
  });

  it('ends the lock when the reason of a refusal cannot be learned either', async () => {
    await begin(); await edit('mine');
    let asks = 0;
    respond = (_path, init) => {
      if (init?.method !== 'POST') { asks += 1; return new Promise(() => {}); }
      const refused = problem(409, 'GRAPH-0003');
      refused.problem.detail = 'Workspace editing is stopped for approval';
      throw refused;
    };
    const limit = ownClock();
    await act(async () => button('editor-save-btn').click());
    await vi.waitFor(() => expect(asks).toBe(1));
    expect(opener().disabled).toBe(true);
    await limit();
    respond = null;
    unlocked();
    expect(buffer().value).toBe('mine');
  });

  it.each(['a1', 'mine newer'])('keeps only an edit when "%s" is typed while the reason of a refusal is asked', async (typed) => {
    await begin(); await edit('mine');
    let reason: (() => void) | undefined;
    respond = (_path, init) => {
      if (init?.method !== 'POST') return new Promise((_, fail) => { reason = () => fail(new TypeError('Failed to fetch')); });
      const refused = problem(409, 'GRAPH-0003');
      refused.problem.detail = 'Workspace editing is stopped for approval';
      throw refused;
    };
    await act(async () => button('editor-save-btn').click());
    await vi.waitFor(() => expect(reason).toBeDefined());
    await edit(typed);
    await act(async () => reason!()); await settle();
    respond = null;
    unlocked();
    expect(buffer().value).toBe(typed);
    otherSaves('theirs');
    await open();
    expect(buffer().value).toBe(typed === 'a1' ? 'theirs' : typed);
    expect(conflict() !== null).toBe(typed !== 'a1');
  });

  // Several presses in one go, before the screen can show that the first one was taken.
  it.each([
    ['save, open', { reads: 0, saves: 1 }], ['open, save', { reads: 1, saves: 0 }],
    ['save, save', { reads: 0, saves: 1 }], ['open, open', { reads: 1, saves: 0 }],
  ])('takes only the first of: %s', async (presses, expected) => {
    await begin(); await edit('mine');
    const wire = hold();
    await act(async () => {
      const save = button('editor-save-btn'), read = opener();
      for (const press of presses.split(', ')) (press === 'save' ? save : read).click();
    });
    await vi.waitFor(() => expect(asked.reads + asked.saves).toBeGreaterThan(0));
    await settle();
    expect(asked).toEqual(expected);
    await wire.answer();
    unlocked();
    expect(buffer().value).toBe('mine');
  });

  it.each<[string, (() => any) | null]>([
    ['is answered', null], ['is not found', refusal(404)], ['is not allowed', refusal(403)], ['meets a server error', refusal(500)],
    ['loses the network', network], ['gets no answer in time', null],
    ['brings an older version', () => ({ ...view(), revision: 1 })],
    ['brings a file that is no text', () => { const now = view(); now.snapshot.files[0].dataBase64 = '/w=='; return now; }],
  ])('ends the lock and keeps the text when the read %s', async (name, how) => {
    await begin(); await edit('a2'); await click('editor-save-btn'); await edit('mine');
    const wire = hold();
    const limit = name.includes('in time') ? ownClock() : null;
    await submit();
    expect(buffer().readOnly).toBe(true);
    if (how) await wire.end(how); else if (limit) await limit(); else await wire.answer();
    wire.free();
    await settle();
    unlocked();
    expect(buffer().value).toBe('mine');
    expect((find('workspace-open-error') ?? find('editor-file-load-error')) === null).toBe(name === 'is answered');
    if (limit) { expect(find('workspace-open-error')!.textContent).toContain('서버의 응답이 없었습니다'); await wire.answer(); expect(buffer().value).toBe('mine'); }
    await edit('mine too');
    await click('editor-save-btn');
    expect(server['a.txt']).toBe('mine too');
  });

  it('keeps the text when another checkout cannot be opened', async () => {
    await begin(); await edit('mine');
    respond = (path) => { if (path.includes('chk_2')) throw problem(404, 'STORE-0022'); return undefined; };
    await open('chk_2');
    unlocked();
    expect(buffer().value).toBe('mine');
  });

  it.each(['mine', 'mine newer', 'a1'])('is not locked, and has "%s", when the editor is left during a save and opened again', async (typed) => {
    await begin(); await edit('mine');
    const wire = hold();
    await startSave();
    if (typed !== 'mine') await edit(typed);
    await act(async () => root.render(<p>another screen</p>));
    await wire.answer(); wire.free();
    await begin();
    unlocked();
    expect(buffer().value).toBe(typed);
    expect(server['a.txt']).toBe('mine');
  });

  // The rules, kept apart from the editor, against many random orders. Few texts are used on purpose, so that someone
  // else often saves what the person has typed or had before.
  it.each(Array.from({ length: 6 }, (_, part) => part))('follows the rules in any order, part %i', async (part) => {
    for (let seed = part * 40; seed < (part + 1) * 40; seed += 1) {
      let state = seed * 7919 + 1;
      const random = (n: number) => { state = (state * 48271) % 2147483647; return state % n; };
      const pick = () => ['a1', 'mine', 'theirs', 'more'][random(4)];
      await act(async () => root.unmount()); root = createRoot(container);
      clearDrafts(); server = { 'a.txt': 'a1' }; revision = 1; respond = null;
      await begin();
      const versions: Record<number, string> = { 1: 'a1' };
      // The version on the screen, the text, the version an unsaved text goes on from (0: none), whether it must ask.
      let held = 1, text = 'a1', base = 0, asks = false;
      let under: { way: 'read' | 'save'; content: string; stored: number } | null = null;
      const wire = hold();
      const steps: string[] = [];
      for (let step = 0; step < 14; step += 1) {
        const what = random(7);
        if (what <= 1) {
          const typed = pick();
          if (typed === buffer().value) continue;
          steps.push(`type ${typed}`);
          await edit(typed);
          if (under?.way !== 'read') {
            text = typed;
            if (!base) base = held;
            if (typed === versions[held] && !under) base = 0;
            if (typed === versions[held]) asks = false;
          }
        } else if (what === 2 && savable()) {
          steps.push('save');
          asked.saves = 0;
          const fresh = held === revision;
          await startSave();
          if (fresh) versions[revision] = text;
          under = { way: 'save', content: text, stored: fresh ? revision : 0 };
        } else if (what === 3) {
          const theirs = pick();
          steps.push(`theirs ${theirs}`);
          otherSaves(theirs); versions[revision] = theirs;
        } else if (what === 4) {
          steps.push('open');
          asked.reads = 0;
          await submit();
          expect(asked.reads, steps.join(', ')).toBe(under ? 0 : 1);
          if (!under) under = { way: 'read', content: '', stored: revision };
        } else if (what === 5 && under) {
          steps.push('answer');
          await wire.answer();
          const done = under; under = null;
          if (done.way === 'read') {
            held = done.stored;
            if (!base) text = versions[held];
            else if (text === versions[held]) { base = 0; asks = false; } else asks = versions[base] !== versions[held];
          } else if (done.stored) { held = done.stored; base = text === done.content ? 0 : held; } else if (text === versions[held]) base = 0;
        } else if (what === 6 && conflict() && !under) {
          const keep = random(2) === 0;
          steps.push(keep ? 'keep mine' : 'take theirs');
          await act(async () => button(keep ? 'conflict-keep-mine' : 'conflict-discard').click());
          asks = false;
          if (keep) base = held; else { base = 0; text = versions[held]; }
        } else continue;
        const order = `${seed}: ${steps.join(', ')}`;
        expect(buffer().value, order).toBe(text);
        expect(conflict() !== null, order).toBe(asks);
        expect(savable(), order).toBe(text !== versions[held] && !asks && !under);
        expect(opener().disabled, order).toBe(under !== null);
        expect(buffer().readOnly, order).toBe((under as { way: string } | null)?.way === 'read');
      }
    }
  }, 60_000);
});
