// @vitest-environment happy-dom
import React, { act } from 'react';
import { createRoot, Root } from 'react-dom/client';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { ResourceExplorer } from '../src/features/desktop/ResourceExplorer';
import { oversizedSamples } from '../src/features/desktop/storageSampleRefusal';
import { clearAuthToken } from '../src/shared/api/client';

const PROJECT = 'prj_0123456789ABCDEFGHJKMNPQRS';
const OPEN = 'run_0123456789ABCDEFGHJKMNPQR1';
const ENDED = 'run_0123456789ABCDEFGHJKMNPQR2';
const FOLDER = 'stc_0123456789ABCDEFGHJKMNPQR1';
const SECOND = 'stc_0123456789ABCDEFGHJKMNPQR2';
const REQUEST = '66666666-6666-4666-8666-666666666666';
const POST = `/v1/projects/${PROJECT}/runs/${OPEN}/storage-samples`;

const folder = (contributionId = FOLDER, status = 'active') => ({
  contributionId, nodeId: 'nod_1', declaredPath: `/data/${contributionId.slice(-1)}`, normalizedPath: '/data', mode: 'read_only',
  status, capacityBytes: 1, availableBytes: 1, registeredAt: '2026-12-01T00:00:00Z', availabilityReason: null,
});
const file = (relativePath: string, byteSize = 12) => ({
  locationId: `dtl_${relativePath}`, contributionId: FOLDER, relativePath, byteSize, checksumSha256: 'a'.repeat(64),
  uri: `inv://${relativePath}`, kind: 'dataset', ready: true,
});
const run = (runId: string, state: string) => ({ runId, projectId: PROJECT, state, version: 1, attempt: 0 });
const receipt = (contributionId = FOLDER) => ({ checkId: 'chk_1', evidenceId: 'evd_1', requestId: REQUEST, contributionId });
const observed = (change: object = {}, contributionId = FOLDER) => ({
  requestId: REQUEST, tenantId: 't', projectId: PROJECT, runId: OPEN, contributionId, status: 'recorded',
  createdAt: '2027-01-01T00:00:00Z', expiresAt: 1798761630, currentHealth: 'unknown', operationalAcceptanceAssessed: false,
  observation: {
    evidenceId: 'evd_1', checkId: 'chk_1', observedAt: 1798761600, integrityVerified: true, sampleHealthy: true,
    sampled: 2, mismatches: 0, unverifiable: 0, examined: 2, unsampled: 0, ...change,
  },
});
const json = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), { status, headers: { 'content-type': status < 400 ? 'application/json' : 'application/problem+json' } });
const problem = (code: string, status: number, detail = 'server words') => json({
  type: 'about:blank', title: 'Refused', status, code, category: code.split('-')[0], detail, retryable: false,
  traceId: 'a'.repeat(32), causeRef: null, evidenceId: null,
}, status);

describe('asking for a storage sample check', () => {
  let container: HTMLDivElement;
  let root: Root;
  let folders: unknown[];
  let runs: unknown[];
  let files: unknown[];
  let onPost: () => Promise<Response> | Response;
  let onRead: () => Promise<Response> | Response;
  let posts: { url: string; key: string | null; body: unknown }[];

  beforeEach(() => {
    (globalThis as any).IS_REACT_ACT_ENVIRONMENT = true;
    clearAuthToken();
    container = document.createElement('div');
    document.body.appendChild(container);
    root = createRoot(container);
    folders = [folder()];
    runs = [run(OPEN, 'running'), run(ENDED, 'succeeded')];
    files = [file('a.bin')];
    posts = [];
    onPost = () => json(receipt(), 201);
    onRead = () => json(observed());
    vi.stubGlobal('fetch', vi.fn(async (input: string, init: RequestInit = {}) => {
      const url = String(input);
      if (init.method === 'POST') {
        posts.push({ url, key: new Headers(init.headers).get('Idempotency-Key'), body: JSON.parse(String(init.body)) });
        return onPost();
      }
      if (url.includes('/storage-samples/')) return onRead();
      if (url.startsWith('/v1/storage/contributions')) return json({ items: folders, nextCursor: null });
      if (url.startsWith('/v1/storage/locations')) return json({ items: files, nextCursor: null });
      if (url.includes('/runs')) return json({ items: runs, nextCursor: null });
      throw new Error(`unexpected request ${url}`);
    }));
  });
  afterEach(() => {
    act(() => root.unmount());
    container.remove();
    vi.unstubAllGlobals();
    vi.useRealTimers();
  });

  const byId = (id: string) => container.querySelector<HTMLElement>(`[data-testid="${id}"]`);
  const button = () => byId('storage-sample-request-btn') as HTMLButtonElement;
  const state = () => byId('storage-sample-state')!;
  const render = (projectId: string | undefined = PROJECT) => act(async () => {
    root.render(<ResourceExplorer nodes={[]} initialTab="storage" projectId={projectId} runId={ENDED} />);
  });
  const press = () => act(async () => { button().click(); });
  const green = () => state().outerHTML.includes('--color-status-online');

  it('asks for the chosen folder under a Run that has not ended, and shows the match with its time', async () => {
    await render();
    expect(state().dataset.state).toBe('none');
    await press();
    expect(posts).toHaveLength(1);
    expect(posts[0].url).toBe(POST);
    expect(posts[0].body).toEqual({ contributionId: FOLDER });
    expect(posts[0].key).toMatch(/^storage-sample-[0-9a-f]{32}$/);
    expect(state().dataset.state).toBe('match');
    expect(state().textContent).toContain('정상: 비교한 파일이 모두 기준과 같음');
    expect(green()).toBe(true);
    expect(byId('storage-sample-observed-at')!.textContent).toContain(new Date(1798761600 * 1000).toLocaleString('ko-KR'));
  });

  it('never looks good while the Node has not answered, nor while the result is unread', async () => {
    let answer!: (value: Response) => void;
    let read!: (value: Response) => void;
    onPost = () => new Promise((resolve) => { answer = resolve; });
    onRead = () => new Promise((resolve) => { read = resolve; });
    await render();
    await press();
    expect(state().dataset.state).toBe('waiting');
    expect(state().textContent).toContain('노드 응답을 기다리는 중');
    expect(green()).toBe(false);
    await act(async () => { answer(json(receipt(), 201)); });
    expect(state().dataset.state).toBe('recorded');
    expect(state().textContent).toContain('결과를 읽는 중');
    expect(green()).toBe(false);
    expect(byId('storage-sample-observed-at')).toBeNull();
    await act(async () => { read(json(observed())); });
    expect(state().dataset.state).toBe('match');
  });

  it.each([
    ['mismatch', { sampleHealthy: false, mismatches: 1 }, '불일치: 기준과 다르거나 없는 파일이 있음'],
    ['unconfirmed', { sampleHealthy: false, unverifiable: 1 }, '정상인지 확인되지 않음'],
  ])('shows a recorded check as %s when the files say so', async (name, change, words) => {
    onRead = () => json(observed(change));
    await render();
    await press();
    expect(state().dataset.state).toBe(name);
    expect(state().textContent).toContain(words);
    expect(green()).toBe(false);
  });

  it('sends one request however often the button is pressed', async () => {
    onPost = () => new Promise(() => undefined);
    await render();
    await act(async () => { button().click(); button().click(); });
    await press();
    expect(posts).toHaveLength(1);
    expect(button().disabled).toBe(true);
  });

  it('continues the same request after a lost answer, also when the screen was closed', async () => {
    onPost = () => { throw new TypeError('Failed to fetch'); };
    await render();
    await press();
    expect(state().dataset.state).toBe('unknown');
    expect(green()).toBe(false);
    expect(button().textContent).toBe('같은 요청으로 다시 확인');
    act(() => root.unmount());
    root = createRoot(container);
    // A newer Run must not take the request over: its key belongs to the first Run.
    runs = [run(OPEN, 'running'), run('run_0123456789ABCDEFGHJKMNPQR3', 'running')];
    await render();
    expect(state().dataset.state).toBe('unknown');
    onPost = () => json(receipt());
    await press();
    expect(posts).toHaveLength(2);
    expect(posts[1]).toEqual(posts[0]);
    expect(state().dataset.state).toBe('match');
    await press();
    expect(posts[2].key).not.toBe(posts[0].key);
  });

  it('gives up waiting in the end and keeps the request', async () => {
    await render();
    vi.useFakeTimers();
    (fetch as any).mockImplementation((_url: string, init: RequestInit) => new Promise((_resolve, reject) => {
      init.signal?.addEventListener('abort', () => reject(new DOMException('Aborted', 'AbortError')));
    }));
    await press();
    expect(state().dataset.state).toBe('waiting');
    await act(async () => { await vi.advanceTimersByTimeAsync(45_000); });
    expect(state().dataset.state).toBe('unknown');
    expect(button().textContent).toBe('같은 요청으로 다시 확인');
  });

  it('says that the earlier request was not recorded once its time has passed', async () => {
    onPost = () => { throw new TypeError('Failed to fetch'); };
    await render();
    await press();
    onPost = () => problem('VERIFY-0030', 422);
    await press();
    expect(posts[1].key).toBe(posts[0].key);
    expect(state().dataset.state).toBe('refused');
    expect(state().textContent).toContain('앞서 보낸 요청은 기록되지 않은 채 30초 시한이 지났습니다');
    await press();
    expect(posts[2].key).not.toBe(posts[0].key);
  });

  it('keeps the request when a repeat only met a busy Node', async () => {
    onPost = () => { throw new TypeError('Failed to fetch'); };
    await render();
    await press();
    onPost = () => problem('NODE-0050', 503);
    await press();
    expect(state().dataset.state).toBe('unknown');
    await press();
    expect(new Set(posts.map((post) => post.key)).size).toBe(1);
  });

  it('does not claim that an earlier request was not recorded when the repeat was refused for another reason', async () => {
    onPost = () => { throw new TypeError('Failed to fetch'); };
    await render();
    await press();
    onPost = () => problem('AUTH-0030', 403);
    await press();
    expect(state().dataset.state).toBe('refused');
    expect(state().textContent).not.toContain('점검이 기록되지 않음');
    expect(state().textContent).toContain('앞서 보낸 요청이 기록됐는지는 알 수 없습니다');
  });

  it('names the files over 1 MiB and warns that the alarm may go on', async () => {
    files = [file('small.bin', 1024 ** 2), file('large.bin', 1024 ** 2 + 1)];
    onPost = () => problem('VERIFY-0030', 422);
    await render();
    await press();
    expect(state().dataset.state).toBe('refused');
    expect(state().textContent).toContain('1 MiB를 넘는 파일이 있어 점검 전체가 거절됐습니다: large.bin.');
    expect(state().textContent).toContain('경보도 꺼지지 않을 수 있습니다');
    expect(state().textContent).toContain('[VERIFY-0030 (422)]');
    expect(green()).toBe(false);
  });

  it('looks only at the files that one check reads', () => {
    const all = Array.from({ length: 33 }, (_, index) => file(`${index}`, index === 32 ? 1024 ** 3 : 1));
    expect(oversizedSamples(all as any)).toEqual([]);
    expect(oversizedSamples(all.slice(1) as any)).toHaveLength(1);
  });

  it.each([
    ['SYS-0001', 503, 'Storage sample collection is not configured', 'refused', '이 서버에 표본 점검이 설정되지 않았습니다'],
    ['SYS-0001', 503, 'Service temporarily unavailable', 'unknown', '설정되지 않았거나 일시적인 장애입니다'],
    ['VERIFY-0031', 409, 'changed', 'refused', '실행이 끝났거나 상태가 바뀌었습니다'],
    ['RES-0004', 404, 'not found', 'refused', '이 폴더를 등록한 사용자만'],
    ['AUTH-0030', 403, 'grant', 'refused', '권한이 없거나'],
    ['NODE-0030', 503, 'unconfirmed', 'refused', '노드에서 쓸 수 있는 답을 받지 못했습니다'],
    ['NODE-0050', 503, 'busy', 'refused', '노드가 다른 일을 처리하고 있습니다'],
    ['RES-0007', 503, 'lock', 'refused', '잠시 뒤 다시 요청하세요'],
    ['GRAPH-0001', 500, 'broken', 'unknown', '점검이 기록됐는지 알 수 없습니다'],
  ])('explains %s %i (%s) as %s', async (code, status, detail, name, words) => {
    onPost = () => problem(code, status, detail);
    await render();
    await press();
    expect(state().dataset.state).toBe(name);
    expect(state().textContent).toContain(words);
    expect(state().textContent).toContain(`[${code} (${status})]`);
    expect(green()).toBe(false);
    await press();
    expect(posts[1].key === posts[0].key).toBe(name === 'unknown');
  });

  it('reads a recorded result again without asking for another check', async () => {
    onRead = () => { throw new TypeError('Failed to fetch'); };
    await render();
    await press();
    expect(state().dataset.state).toBe('recorded');
    expect(state().textContent).toContain('결과를 읽지 못함');
    expect(green()).toBe(false);
    onRead = () => json(observed());
    await act(async () => { byId('storage-sample-read-btn')!.click(); });
    expect(state().dataset.state).toBe('match');
    expect(posts).toHaveLength(1);
  });

  it('does not take another folder\'s receipt or result', async () => {
    onPost = () => json(receipt(SECOND), 201);
    await render();
    await press();
    expect(state().dataset.state).toBe('unknown');
    onPost = () => json(receipt(), 201);
    onRead = () => json(observed({}, SECOND));
    await press();
    expect(state().dataset.state).toBe('recorded');
    expect(green()).toBe(false);
  });

  it('keeps each folder\'s result under its own folder', async () => {
    folders = [folder(), folder(SECOND)];
    await render();
    await press();
    expect(green()).toBe(true);
    const select = byId('storage-sample-folder') as HTMLSelectElement;
    await act(async () => { select.value = SECOND; select.dispatchEvent(new Event('change', { bubbles: true })); });
    expect(state().dataset.state).toBe('none');
    expect(green()).toBe(false);
  });

  it.each([
    ['no folder of their own', () => { folders = []; }, '폴더를 등록한 사용자만 요청할 수 있고'],
    ['no active folder', () => { folders = [folder(FOLDER, 'revoked')]; }, '활성 상태인 폴더가 없어'],
    ['only ended Runs', () => { runs = [run(ENDED, 'succeeded'), run(OPEN, 'recovering')]; }, '끝나지 않은 실행이 없어'],
  ])('cannot be pressed with %s, and says why', async (_name, arrange, words) => {
    arrange();
    await render();
    expect(button().disabled).toBe(true);
    expect(byId('storage-sample-blocked')!.textContent).toContain(words);
    expect(button().getAttribute('aria-describedby')).toBe('storage-sample-blocked');
    await press();
    expect(posts).toHaveLength(0);
  });
});
