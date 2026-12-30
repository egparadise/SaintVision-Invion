// @vitest-environment happy-dom
import React from 'react';
import { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { InvFileExplorer } from '../src/features/desktop/InvFileExplorer';
import { InvUserFilesPanel } from '../src/features/desktop/InvUserFilesPanel';
import { fabricObservation } from '../src/shared/api/fabricObservation';
import { downloadUserFile, runUpload, saveUserFile, type SaveFolder, type UploadProgress } from '../src/shared/api/userFiles';
import { calculateSha256 } from '../src/shared/utils/crypto';
import { Sha256Stream } from '../src/shared/utils/sha256Stream';

const PROJECT = 'prj_01ARZ3NDEKTSV4RRFFQ69G5FAV';
const ROOT = `/v1/projects/${PROJECT}/storage`;
const uuid = (n: number) => `00000000-0000-4000-8000-${String(n).padStart(12, '0')}`;
const json = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), { status, headers: { 'content-type': 'application/json' } });
const problem = (status: number, code: string, detail: string) => json({
  type: 'about:blank', title: 'Rejected', status, code, category: code.split('-')[0], detail, retryable: false,
  traceId: 'a'.repeat(32), causeRef: null, evidenceId: null,
}, status);

/** The 0084 contract in memory: 4-byte parts, one stored attempt per slot. */
class Server {
  limits = { maxFileBytes: 64, partBytes: 4, maxParts: 3200, availableBytes: 64, availableUploads: 1 };
  uploads: any[] = [];
  calls: string[] = [];
  keys: string[] = [];
  autoReady = true;
  before: (call: string) => Response | Promise<Response> | null = () => null;
  corruptDownload = false;

  private view(u: any) {
    const file = u.state === 'ready'
      ? { objectId: u.objectId, versionId: u.versionId, name: u.name, sizeBytes: u.size, sha256: u.sha256, uri: `inv://files/${u.objectId}/${u.versionId}` }
      : null;
    const parts = [...u.parts.entries()].sort((a: any, b: any) => a[0] - b[0])
      .map(([index, p]: any) => ({ index, sizeBytes: p.bytes.length, sha256: p.sha256 }));
    return { uploadId: u.id, name: u.name, sizeBytes: u.size, state: u.state, expiresAt: '2027-01-01T00:00:00Z', verifiedBytes: u.state === 'ready' ? u.size : 0, parts, file };
  }

  async finish(u: any) {
    const bytes = new Uint8Array(u.size);
    for (const [index, p] of u.parts) bytes.set(p.bytes, index * 4);
    Object.assign(u, { state: 'ready', bytes, sha256: await calculateSha256(bytes) });
  }

  fetch = async (input: any, init: any = {}): Promise<Response> => {
    const url = String(input);
    const method = init.method ?? 'GET';
    if (!url.startsWith(ROOT)) return json({ items: [], nextCursor: null });
    const path = url.slice(ROOT.length);
    const call = `${method} ${path}`;
    this.calls.push(call);
    if (init.signal?.aborted) throw new DOMException('aborted', 'AbortError');
    const override = await this.before(call);
    if (override) return override;
    if (path.startsWith('/locations')) return json({ items: [], nextCursor: null });
    if (path === '/uploads/limits') return json(this.limits);
    if (path === '/files') return json({ items: this.uploads.filter((u) => u.state === 'ready').map((u) => this.view(u).file), nextCursor: null });
    if (path.startsWith('/files/resolve')) {
      const uri = new URLSearchParams(path.split('?')[1]).get('uri');
      const file = this.uploads.map((u) => this.view(u).file).find((f) => f?.uri === uri);
      return file ? json(file) : problem(404, 'STORE-0002', 'File unavailable');
    }
    if (path.endsWith('/content')) {
      const u = this.uploads.find((x) => path.includes(x.objectId));
      const bytes = u.bytes.slice();
      if (this.corruptDownload) bytes[0] ^= 1;
      return new Response(bytes);
    }
    if (call === 'POST /uploads') {
      const key = new Headers(init.headers).get('Idempotency-Key')!;
      this.keys.push(key);
      const { name, sizeBytes } = JSON.parse(init.body);
      let u = this.uploads.find((x) => x.key === key);
      if (!u) {
        if (!this.limits.availableUploads) return problem(409, 'RES-0001', 'Upload budget exhausted');
        const n = this.uploads.length + 1;
        u = { key, id: uuid(n), objectId: uuid(100 + n), versionId: uuid(200 + n), name, size: sizeBytes, state: 'uploading', parts: new Map() };
        this.uploads.push(u);
      }
      return json({ uploadId: u.id, state: u.state, expiresAt: '2027-01-01T00:00:00Z', partBytes: 4 }, 201);
    }
    const u = this.uploads.find((x) => path.includes(x.id));
    if (method === 'GET') return json(this.view(u));
    if (method === 'DELETE') {
      if (!['uploading', 'verifying', 'cancelled'].includes(u.state)) return problem(409, 'IDEM-0001', 'Upload state or content conflicts');
      u.state = 'cancelled';
      return json({ uploadId: u.id, state: u.state });
    }
    if (method === 'PUT') {
      const index = Number(path.split('/').pop());
      const bytes = new Uint8Array(init.body);
      expect(new Headers(init.headers).get('Content-Type')).toBe('application/octet-stream');
      const sha256 = await calculateSha256(bytes);
      const old = u.parts.get(index);
      if (u.state !== 'uploading' || (old && old.sha256 !== sha256)) return problem(409, 'IDEM-0001', 'Upload state or content conflicts');
      u.parts.set(index, { bytes, sha256 });
      return json({ index, sizeBytes: bytes.length, sha256 });
    }
    u.state = 'verifying';
    if (this.autoReady) await this.finish(u);
    return json({ uploadId: u.id, state: u.state }, 202);
  };

  puts = () => this.calls.filter((c) => c.startsWith('PUT')).map((c) => Number(c.split('/').pop()));
}

const makeFile = (text: string, name = 'scan.bin') => new File([text], name, { lastModified: 1_700_000_000_000 });
let server: Server;

beforeEach(() => {
  server = new Server();
  vi.stubGlobal('fetch', vi.fn(server.fetch));
});
afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

describe('runUpload', () => {
  const run = (file: File, more: Partial<Parameters<typeof runUpload>[0]> = {}) => {
    const seen: UploadProgress[] = [];
    const sleep = vi.fn(async () => undefined);
    const result = runUpload({ projectId: PROJECT, file, signal: new AbortController().signal, onProgress: (p) => seen.push(p), sleep, ...more });
    return { seen, sleep, result };
  };

  it('reads the limits first, sends every part and reports ready only after the server verified it', async () => {
    server.autoReady = false;
    const { seen, result } = run(makeFile('abcdefghij'), {
      sleep: async () => { await server.finish(server.uploads[0]); },
    });
    const end = await result;
    expect(server.calls.slice(0, 2)).toEqual(['GET /uploads/limits', 'POST /uploads']);
    expect(server.puts()).toEqual([0, 1, 2]);
    expect(seen.map((p) => p.phase)).toContain('verifying');
    expect(seen.filter((p) => p.phase === 'uploading').map((p) => p.sentBytes)).toEqual([0, 4, 8, 10]);
    expect(end).toMatchObject({ phase: 'ready', verifiedBytes: 10, file: { sha256: await calculateSha256('abcdefghij') } });
  });

  it.each([
    ['larger than the server maximum', { maxFileBytes: 9 }, '최대 9 바이트'],
    ['larger than the free space', { availableBytes: 9 }, '남은 저장 공간이 9 바이트'],
    ['no free upload slot', { availableUploads: 0 }, '동시에 올릴 수 있는 건수'],
  ])('refuses a file before reading or starting it: %s', async (_, limits, text) => {
    Object.assign(server.limits, limits);
    const file = makeFile('abcdefghij');
    const slice = vi.spyOn(file, 'slice');
    await expect(run(file).result).rejects.toThrow(text);
    expect(slice).not.toHaveBeenCalled();
    expect(server.calls).toEqual(['GET /uploads/limits']);
  });

  it('finds the unfinished upload of the same file and sends only the missing parts', async () => {
    const stopped = new AbortController();
    server.before = (call) => { if (call.endsWith('/parts/1')) stopped.abort(); return null; };
    await expect(run(makeFile('abcdefghij'), { signal: stopped.signal }).result).rejects.toThrow();
    server.uploads[0].parts.delete(1);
    server.before = () => null;
    server.calls = [];
    server.limits.availableUploads = 0; // Its own unfinished upload takes the only slot.
    await expect(run(makeFile('abcdefghij')).result).rejects.toMatchObject({ mayResume: true });
    expect((await run(makeFile('abcdefghij'), { resumeOnly: true }).result).phase).toBe('ready');
    expect(server.puts()).toEqual([1, 2]);
    expect(server.uploads).toHaveLength(1);
    expect(new Set(server.keys).size).toBe(1);
    expect(localStorage.length + sessionStorage.length).toBe(0);
  });

  it('never mixes different contents into one upload', async () => {
    const stopped = new AbortController();
    server.before = (call) => { if (call.endsWith('/parts/1')) stopped.abort(); return null; };
    await expect(run(makeFile('abcdefghij'), { signal: stopped.signal }).result).rejects.toThrow();
    server.before = () => null;
    server.calls = [];
    await expect(run(makeFile('XXXXefghij')).result).rejects.toThrow('내용이 다릅니다');
    expect(server.puts()).toEqual([]);
  });

  it('does not store the same finished file twice, but does store changed contents', async () => {
    await run(makeFile('abcdefghij')).result;
    server.calls = [];
    expect((await run(makeFile('abcdefghij')).result).note).toContain('이미 올라가 있어');
    expect(server.puts()).toEqual([]);
    expect((await run(makeFile('abcdefghiZ')).result).phase).toBe('ready');
    expect(server.uploads).toHaveLength(2);
  });

  it('waits while the server clears a failed attempt, and accepts a part whose answer was lost', async () => {
    let blocked = 2;
    let lost = true;
    server.before = async (call) => {
      if (call.endsWith('/parts/0') && blocked-- > 0) return problem(503, 'STORE-0001', 'Previous part publication is still settling');
      if (call.endsWith('/parts/1') && lost) {
        lost = false;
        const bytes = new TextEncoder().encode('efgh');
        server.uploads[0].parts.set(1, { bytes, sha256: await calculateSha256(bytes) });
        throw new TypeError('Failed to fetch');
      }
      return null;
    };
    const { seen, sleep, result } = run(makeFile('abcdefghij'));
    expect((await result).phase).toBe('ready');
    expect(sleep.mock.calls.map(([ms]) => ms)).toEqual([30_000, 30_000]);
    expect(seen.find((p) => p.phase === 'waiting')?.note).toContain('이전 저장 시도를 정리하는 중');
    expect(server.puts()).toEqual([0, 0, 0, 1, 2]);
  });

  it('treats a repeated conflict as different contents instead of waiting for minutes', async () => {
    server.before = (call) => (call.startsWith('PUT') ? problem(409, 'IDEM-0001', 'Upload state or content conflicts') : null);
    const { sleep, result } = run(makeFile('abcd'));
    await expect(result).rejects.toThrow('내용이 다릅니다');
    expect(sleep).toHaveBeenCalledTimes(1);
  });

  it('repeats a start the server could not take yet with the same key', async () => {
    let refused = 1;
    server.before = (call) => (call === 'POST /uploads' && refused-- > 0 ? problem(503, 'STORE-0001', 'File storage unavailable') : null);
    const { result } = run(makeFile('abcd'));
    expect((await result).phase).toBe('ready');
    expect(server.calls.filter((c) => c === 'POST /uploads')).toHaveLength(2);
    expect(server.uploads).toHaveLength(1);
  });

  it.each(['failed', 'expired', 'cancelled'])('ends as %s when the server says so', async (state) => {
    server.autoReady = false;
    const { result } = run(makeFile('abcd'), { sleep: async () => { server.uploads[0].state = state; } });
    expect(await result).toMatchObject({ phase: state, file: null });
  });

  it('stops at once when permission is gone', async () => {
    server.before = (call) => (call.endsWith('/parts/1') ? problem(403, 'AUTH-0030', 'Project permission is unavailable') : null);
    const { sleep, result } = run(makeFile('abcdefghij'));
    await expect(result).rejects.toThrow('Project permission is unavailable');
    expect(sleep).not.toHaveBeenCalled();
  });
});

/** A chosen folder: bytes appear in a file only at close, as in the File System Access API. */
function saveFolder(files: Record<string, string> = {}) {
  const folder: SaveFolder = {
    getFileHandle: async (name, options) => {
      if (!(name in files)) {
        if (!options?.create) throw new DOMException('missing', 'NotFoundError');
        files[name] = '';
      }
      return {
        createWritable: async () => {
          let pending = '';
          return {
            write: async (bytes) => { pending += new TextDecoder().decode(bytes); },
            close: async () => { files[name] = pending; },
            abort: async () => { pending = ''; },
          };
        },
      };
    },
    removeEntry: async (name) => { delete files[name]; },
  };
  return { files, folder };
}

describe('download', () => {
  it('returns bytes only when size and SHA-256 match', async () => {
    const end = await runUpload({ projectId: PROJECT, file: makeFile('abcdefghij'), signal: new AbortController().signal, onProgress: () => undefined });
    const blob = await downloadUserFile(PROJECT, end.file!, () => undefined);
    expect(await blob.text()).toBe('abcdefghij');
    server.corruptDownload = true;
    await expect(downloadUserFile(PROJECT, end.file!, () => undefined)).rejects.toThrow('저장하지 않았습니다');
  });

  it('writes straight to a new file and never touches one that was there', async () => {
    const end = await runUpload({ projectId: PROJECT, file: makeFile('abcdefghij'), signal: new AbortController().signal, onProgress: () => undefined });
    const file = { ...end.file!, name: 'scan.bin' };
    const good = saveFolder();
    expect(await saveUserFile(PROJECT, file, good.folder, () => undefined)).toBe('scan.bin');
    expect(good.files).toEqual({ 'scan.bin': 'abcdefghij' });

    const mine = { 'scan.bin': 'my own file', 'scan (1).bin': '' };
    const again = saveFolder({ ...mine });
    expect(await saveUserFile(PROJECT, file, again.folder, () => undefined)).toBe('scan (2).bin');
    expect(again.files).toEqual({ ...mine, 'scan (2).bin': 'abcdefghij' });

    const stopped = saveFolder({ ...mine });
    const stop = new AbortController();
    await expect(saveUserFile(PROJECT, file, stopped.folder, () => stop.abort(), stop.signal)).rejects.toThrow();
    expect(stopped.files).toEqual(mine);

    server.corruptDownload = true;
    const altered = saveFolder({ ...mine });
    await expect(saveUserFile(PROJECT, file, altered.folder, () => undefined)).rejects.toThrow('저장하지 않았습니다');
    expect(altered.files).toEqual(mine);
  });

  it('replaces characters a file system refuses in the saved name', async () => {
    const end = await runUpload({ projectId: PROJECT, file: makeFile('abcdefghij'), signal: new AbortController().signal, onProgress: () => undefined });
    const place = saveFolder();
    expect(await saveUserFile(PROJECT, { ...end.file!, name: '흉부 <1>: a/b.' }, place.folder, () => undefined)).toBe('흉부 _1__ a_b');
  });

  it('hashes a stream exactly like WebCrypto at every block boundary', async () => {
    for (const size of [0, 1, 55, 56, 63, 64, 65, 119, 120, 128, 1000, 70_001]) {
      const data = Uint8Array.from({ length: size }, (_, i) => (i * 31 + size) & 255);
      const hash = new Sha256Stream();
      for (let at = 0; at < size; at += 37) hash.update(data.subarray(at, at + 37));
      expect(hash.hex(), String(size)).toBe(await calculateSha256(data));
    }
  });
});

describe('screen', () => {
  let container: HTMLDivElement;
  let root: Root;
  const get = (id: string) => container.querySelector(`[data-testid="${id}"]`) as HTMLElement | null;
  const settle = async (done: () => boolean) => {
    for (let i = 0; i < 100 && !done(); i += 1) await act(async () => { await new Promise((r) => setTimeout(r, 5)); });
    expect(done()).toBe(true);
  };
  const choose = async (file: File) => {
    const input = get('user-file-input') as HTMLInputElement;
    Object.defineProperty(input, 'files', { configurable: true, value: [file] });
    await act(async () => { input.dispatchEvent(new Event('change', { bubbles: true })); });
  };
  const click = async (id: string) => act(async () => { get(id)!.click(); });

  beforeEach(() => {
    (globalThis as any).IS_REACT_ACT_ENVIRONMENT = true;
    container = document.createElement('div');
    document.body.appendChild(container);
    root = createRoot(container);
  });
  afterEach(async () => {
    await act(async () => root.unmount());
    container.remove();
  });

  it('uploads the chosen file and lists it', async () => {
    await act(async () => root.render(<InvUserFilesPanel projectId={PROJECT} />));
    await settle(() => Boolean(get('user-files-empty')));
    await choose(makeFile('abcdefghij'));
    await settle(() => Boolean(get('user-files-list')));
    expect(get('user-upload')!.dataset.phase).toBe('ready');
    expect(get('user-files-list')!.textContent).toContain('scan.bin');
  });

  it('shows the refusal and offers only to look for an earlier upload', async () => {
    server.limits.availableUploads = 0;
    await act(async () => root.render(<InvUserFilesPanel projectId={PROJECT} />));
    await choose(makeFile('abcdefghij'));
    await settle(() => Boolean(get('user-upload-problem')));
    expect(get('user-upload-problem')!.textContent).toContain('동시에 올릴 수 있는 건수');
    expect(get('user-upload-resume')!.textContent).toContain('이전에 올리던');
    await click('user-upload-resume');
    await settle(() => (get('user-upload-problem')?.textContent ?? '').includes('Upload budget exhausted'));
    expect(server.puts()).toEqual([]);
  });

  it('stops, continues and cancels', async () => {
    let release: () => void = () => undefined;
    server.before = (call) => (call.endsWith('/parts/1') ? new Promise((_, reject) => { release = () => reject(new DOMException('x', 'AbortError')); }) : null);
    await act(async () => root.render(<InvUserFilesPanel projectId={PROJECT} />));
    await choose(makeFile('abcdefghij'));
    await settle(() => server.puts().includes(1));
    await click('user-upload-stop');
    await act(async () => release());
    expect(get('user-upload-problem')!.textContent).toContain('멈췄습니다');
    server.before = () => null;
    server.autoReady = false;
    await click('user-upload-resume');
    await settle(() => get('user-upload')!.dataset.phase === 'verifying');
    expect(server.puts()).toEqual([0, 1, 1, 2]);
    await click('user-upload-cancel');
    await settle(() => get('user-upload')!.dataset.phase === 'cancelled');
    expect(get('user-upload-status')!.textContent).toContain('취소했습니다');
  });

  it('shows the finished file when completion wins over cancelling', async () => {
    server.autoReady = false;
    await act(async () => root.render(<InvUserFilesPanel projectId={PROJECT} />));
    await choose(makeFile('abcd'));
    await settle(() => get('user-upload')?.dataset.phase === 'verifying');
    await server.finish(server.uploads[0]);
    await click('user-upload-cancel');
    await settle(() => get('user-upload')!.dataset.phase === 'ready');
    expect(get('user-upload-note')!.textContent).toContain('먼저 끝났습니다');
  });

  it('tells stored files from registered locations and says registration sends nothing', async () => {
    await runUpload({ projectId: PROJECT, file: makeFile('abcd'), signal: new AbortController().signal, onProgress: () => undefined });
    vi.spyOn(fabricObservation, 'contributions').mockResolvedValue({ items: [] } as any);
    vi.spyOn(fabricObservation, 'projectLocations').mockResolvedValue({
      items: [{ locationId: 'loc_1', uri: 'inv://datasets/a@1.0.0/x', kind: 'dataset', byteSize: 3, checksumSha256: null }], nextCursor: null,
    } as any);
    await act(async () => root.render(<InvFileExplorer projectId={PROJECT} />));
    await settle(() => Boolean(get('user-files-list')) && Boolean(get('inv-catalogue-list')));
    expect(get('user-files-list')!.querySelector('[data-testid="storage-origin-server"]')).not.toBeNull();
    expect(get('inv-catalogue-list')!.querySelector('[data-testid="storage-origin-contribution"]')).not.toBeNull();
    expect(get('inv-catalogue-upload-panel')!.textContent).toContain('파일을 올리지 않습니다');
    const uri = `inv://files/${uuid(101)}/${uuid(201)}`;
    const input = get('inv-canonical-uri-input') as HTMLInputElement;
    await act(async () => {
      Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')!.set!.call(input, uri);
      input.dispatchEvent(new Event('input', { bubbles: true }));
    });
    await click('inv-canonical-lookup-btn');
    await settle(() => Boolean(get('inv-found-user-file')));
    expect(get('inv-found-user-file')!.textContent).toContain('scan.bin');
  });

  it('asks for a folder only for a large file, and warns about memory where that is impossible', async () => {
    const file = { objectId: uuid(1), versionId: uuid(2), sha256: 'a'.repeat(64), uri: `inv://files/${uuid(1)}/${uuid(2)}` };
    const big = { ...file, name: 'big.bin', sizeBytes: 100 * 1024 * 1024 };
    const small = { ...file, name: 'small.bin', sizeBytes: 100 * 1024 * 1024 - 1 };
    const { UserFileRow } = await import('../src/features/desktop/InvUserFilesPanel');
    const show = (item: typeof big) => act(async () => { root.render(<UserFileRow key={item.name} projectId={PROJECT} file={item} />); });
    const press = () => act(async () => {
      container.querySelector<HTMLButtonElement>(`[data-testid="user-file-download-${file.objectId}"]`)!.click();
      await new Promise((resolve) => setTimeout(resolve, 20));
    });
    await show(big);
    expect(container.textContent).toContain('메모리를 약 100 MiB');
    await show(small);
    expect(container.textContent).not.toContain('메모리');

    const chosen = saveFolder();
    const picker = vi.fn().mockRejectedValueOnce(new DOMException('closed', 'AbortError')).mockResolvedValue(chosen.folder);
    vi.stubGlobal('showDirectoryPicker', picker);
    try {
      server.calls.length = 0;
      await press();
      expect(picker).not.toHaveBeenCalled();
      expect(server.calls).toHaveLength(1);

      await show(big);
      expect(container.textContent).not.toContain('메모리');
      server.calls.length = 0;
      await press();
      expect(picker).toHaveBeenCalledWith({ mode: 'readwrite' });
      expect(server.calls).toEqual([]);
      expect(container.querySelector('[role="alert"]')).toBeNull();
      // The server has no such file: the failure is told and the folder stays as it was.
      await press();
      expect(server.calls).toHaveLength(1);
      expect(container.querySelector('[role="alert"]')).not.toBeNull();
      expect(chosen.files).toEqual({});
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it('says so when the server has no upload feature', async () => {
    server.before = () => new Response('Not Found', { status: 404 });
    await act(async () => root.render(<InvUserFilesPanel projectId={PROJECT} />));
    await settle(() => Boolean(get('user-files-error')));
    expect(get('user-files-error')!.textContent).toContain('파일 올리기 기능이 없습니다');
  });
});
