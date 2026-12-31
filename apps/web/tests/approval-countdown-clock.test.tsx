// @vitest-environment happy-dom
import React, { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import type { ApprovalItem } from '../src/contracts/types';

const SERVER = Date.parse('2026-12-31T10:00:00Z');
const CHECKING = '시간을 다시 확인하는 중';
const BLOCKED = '서버에서 시간을 확인하지 못해 승인을 막아 두었습니다.';
const approval = {
  id: 'apr', projectId: 'prj', runId: 'run', requestedBy: 'someone', requiredApprovals: 2, status: 'pending',
  actionDigest: 'a'.repeat(64), boundRunVersion: 1, riskLevel: 'L2', command: 'x', policyReason: 'p',
  expiresAt: new Date(SERVER + 121_000).toISOString(),
} as ApprovalItem;
const shown = { approvalId: 'apr', projectId: 'prj', actionDigest: 'a'.repeat(64), runVersion: 1 };

let root: Root;
let box: HTMLDivElement;
let monotonic: number;
/** What the server really has; the PC's two clocks are moved separately. */
let server: number;
let answer: (url: string, init: RequestInit) => Promise<Response>;
let requests: { url: string; method: string }[];

const time = () => box.querySelector('.approval-time-left')!.children[1].textContent;
const words = () => box.querySelector('[data-testid="approval-expiry-warning"]')!.textContent;
const button = (label: string) => [...box.querySelectorAll('button')].find((b) => b.textContent?.trim() === label);
const posts = () => requests.filter((r) => r.method === 'POST').length;

const reply = (serverMs: number, status = 200, body: unknown = { items: [], nextCursor: null, nonce: 'n' }) =>
  new Response(JSON.stringify(body), {
    status, headers: { Date: new Date(serverMs).toUTCString(), 'Content-Type': 'application/json' },
  });
const settle = () => act(async () => { for (let i = 0; i < 20; i += 1) await Promise.resolve(); });
/** Time passes for the server, the PC's date and the monotonic clock; no timer runs. */
const pass = (ms: number, { wall = ms, mono = ms } = {}) => {
  server += ms;
  vi.setSystemTime(Date.now() + wall);
  monotonic += mono;
};
const nextTimer = async () => { act(() => { vi.advanceTimersToNextTimer(); }); await settle(); };
/** Ten ordinary seconds, in which the timers run. */
const tenSeconds = async () => {
  for (let i = 0; i < 10; i += 1) {
    const wall = Date.now() + 1_000;
    pass(1_000, { wall: 0 });
    act(() => { vi.advanceTimersByTime(1_000); vi.setSystemTime(wall); });
  }
  await settle();
};
const windowSeen = async () => { act(() => { document.dispatchEvent(new Event('visibilitychange')); }); await settle(); };
const read = async () => {
  const { apiClient } = await import('../src/shared/api/client');
  return apiClient('/v1/projects').catch(() => {});
};
const open = async () => {
  await read();
  const { ApprovalDetail } = await import('../src/features/approvals/ApprovalDetail');
  const { approveReviewed } = await import('../src/shared/api/approvalReview');
  const { decideApproval } = await import('../src/shared/api/kernelMutations');
  await act(async () => root.render(<ApprovalDetail approval={approval} currentUserId="reviewer" reviewedAction={shown}
    onApprove={async () => { await approveReviewed(approval, shown).catch(() => {}); }}
    onReject={async () => { await decideApproval(approval, 'reject').catch(() => {}); }} />));
  requests = [];
};

beforeEach(() => {
  (globalThis as any).IS_REACT_ACT_ENVIRONMENT = true;
  vi.resetModules();
  vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout', 'setInterval', 'clearInterval', 'Date'] });
  vi.setSystemTime(SERVER);
  server = SERVER;
  monotonic = 5_000;
  requests = [];
  answer = async () => reply(server);
  vi.spyOn(performance, 'now').mockImplementation(() => monotonic);
  vi.stubGlobal('fetch', vi.fn((url: string, init: RequestInit = {}) => {
    requests.push({ url: String(url), method: init.method ?? 'GET' });
    return answer(String(url), init);
  }));
  box = document.body.appendChild(document.createElement('div'));
  root = createRoot(box);
});
afterEach(() => {
  act(() => root.unmount());
  box.remove();
  vi.useRealTimers();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

const never = () => new Promise<Response>(() => {});
async function expectBlocked() {
  expect(time()).toBe(CHECKING);
  expect(button('승인 확정')!.disabled).toBe(true);
  expect(button('반려')!.disabled).toBe(false);
  const { approveReviewed } = await import('../src/shared/api/approvalReview');
  const { decideApproval } = await import('../src/shared/api/kernelMutations');
  const before = posts();
  await expect(approveReviewed(approval, shown)).rejects.toThrow('다시 확인하고 있어');
  await expect(decideApproval(approval, 'approve')).rejects.toThrow('다시 확인하고 있어');
  expect(posts()).toBe(before);
}

it.each([['an hour slow', -3_600_000], ['right', 0], ['an hour fast', 3_600_000]])(
  'counts by the server time when the PC clock is %s', async (_name, wrong) => {
    vi.setSystemTime(SERVER + wrong);
    await open();
    expect(time()).toBe('02:00');
    expect(button('승인 확정')!.disabled).toBe(false);
    pass(60_000);
    await nextTimer(); // A minute without a timer: asked again, and right.
    expect(requests).toHaveLength(1);
    expect([time(), words()]).toEqual(['01:00', '곧 만료됩니다']);
  });

it('never shows an approval that is over as open after a sleep of 120 seconds that stopped the monotonic clock', async () => {
  await open();
  pass(61_000);
  await nextTimer();
  expect(time()).toBe('00:59');
  answer = never;
  pass(120_000, { mono: 0 });
  act(() => { button('승인 확정')!.click(); }); // Before any timer or event has run.
  await settle();
  expect(posts()).toBe(0);
  await nextTimer();
  await expectBlocked();
  answer = async () => reply(server);
  await tenSeconds();
  act(() => { button('시간 다시 확인')!.click(); });
  await settle();
  expect(time()).toBe('만료됨 (00:00)');
  expect(button('승인 확정')!.disabled).toBe(true);
  expect(posts()).toBe(0);
});

it('asks at once when the window is seen again, and goes on with the new time', async () => {
  await open();
  pass(75_000);
  let release!: (r: Response) => void;
  answer = () => new Promise((r) => { release = r; });
  await windowSeen();
  expect(requests).toEqual([{ url: '/v1/projects/prj/approvals?limit=1', method: 'GET' }]);
  await expectBlocked();
  await act(async () => { release(reply(server)); });
  await settle();
  expect([time(), words()]).toEqual(['00:45', '곧 만료됩니다']);
  expect(button('승인 확정')!.disabled).toBe(false);
  answer = async () => reply(server);
  await act(async () => { button('승인 확정')!.click(); });
  await settle();
  expect(posts()).toBe(2); // The challenge and the vote.
});

it.each([['forward', 86_400_000], ['back', -86_400_000], ['forward a little', 2_500], ['back a little', -2_500]])(
  'asks again when only the PC clock is moved %s', async (_name, moved) => {
    await open();
    answer = never;
    pass(0, { wall: moved });
    await nextTimer();
    await expectBlocked();
  });

it.each([1_900, -1_900])('keeps the time when the clocks differ by only %i ms', async moved => {
  await open();
  pass(0, { wall: moved });
  await nextTimer();
  expect(time()).toBe('02:00');
  expect(requests).toEqual([]);
});

it.each([
  ['an error', async () => reply(server, 503)],
  ['a refusal', async () => reply(server, 403)],
  ['no connection', async () => { throw new TypeError('Failed to fetch'); }],
  ['an answer without the time', async () => new Response('{}', { status: 200 })],
])('stays blocked after %s, and offers to try again', async (_name, bad) => {
  await open();
  answer = bad as typeof answer;
  await windowSeen();
  expect(words()).toBe(BLOCKED);
  await expectBlocked();
  await act(async () => { button('시간 다시 확인')!.click(); });
  await settle();
  expect(requests.length).toBe(2);
  await expectBlocked();
  answer = async () => reply(server);
  await act(async () => { button('시간 다시 확인')!.click(); });
  await settle();
  expect([time(), words()]).toEqual(['02:00', '']);
  expect(button('시간 다시 확인')).toBeUndefined();
});

it('stays blocked without any answer, says so after ten seconds, and any later fresh answer opens it', async () => {
  await open();
  answer = never;
  await windowSeen();
  expect([time(), words(), button('시간 다시 확인')]).toEqual([CHECKING, '', undefined]);
  await tenSeconds();
  expect(words()).toBe(BLOCKED);
  await expectBlocked();
  answer = async () => reply(server);
  await act(async () => { await read(); }); // Such as the list, which the app reads every five seconds.
  expect([time(), words()]).toEqual(['01:50', '']);
});

it.each([['with the time from before', 0], ['with the right time', 100_000]])(
  'is not opened by a late answer to an earlier request (%s)', async (_name, stamped) => {
    await open();
    let late!: (r: Response) => void;
    answer = () => new Promise((r) => { late = r; });
    const earlier = read(); // Sent before the sleep.
    await settle();
    const sentBefore = late;
    pass(100_000, { mono: 0 });
    answer = never;
    await act(async () => { sentBefore(reply(SERVER + stamped)); await earlier; }); // Arrives before anything else has run.
    await expectBlocked();
    await nextTimer();
    await expectBlocked();
  });

it('is not opened by the answer to a check that a second sleep made old', async () => {
  await open();
  const waiting: ((r: Response) => void)[] = [];
  answer = () => new Promise((r) => { waiting.push(r); });
  await windowSeen();
  const first = server;
  pass(50_000, { mono: 0 });
  await act(async () => { waiting[0](reply(first)); });
  await settle();
  await expectBlocked();
  expect(waiting.length).toBe(2);
  await act(async () => { waiting[1](reply(server)); });
  await settle();
  expect(time()).toBe('01:10');
});

it('sends no vote when the PC slept between the challenge and the vote', async () => {
  await open();
  let challenge!: (r: Response) => void;
  answer = () => new Promise((r) => { challenge = r; });
  await act(async () => { button('승인 확정')!.click(); });
  await settle();
  expect(posts()).toBe(1);
  const answered = challenge;
  pass(120_000, { mono: 0 });
  await act(async () => { answered(reply(server)); });
  await settle();
  expect(requests.filter((r) => r.method === 'POST').map((r) => r.url)).toEqual(['/v1/projects/prj/approvals/apr/challenge']);
});

it('still lets a request be rejected while the time is in doubt', async () => {
  await open();
  answer = async () => reply(server, 503);
  await windowSeen();
  await expectBlocked();
  answer = async (url) => (url.endsWith('limit=1') ? reply(server, 503) : reply(server));
  await act(async () => { button('반려')!.click(); });
  await act(async () => { button('반려 확인')!.click(); });
  await settle();
  expect(posts()).toBe(2);
});

it('expires on time and stops the approval of an expired request', async () => {
  await open();
  pass(121_000);
  const { approveReviewed } = await import('../src/shared/api/approvalReview');
  await expect(approveReviewed(approval, shown)).rejects.toThrow('다시 검토');
  await nextTimer();
  expect(time()).toBe('만료됨 (00:00)');
  expect([...box.querySelectorAll('button')].every((b) => b.disabled)).toBe(true);
  expect(posts()).toBe(0);
});

it('takes a slow answer for no more than it proves, and does not jump for the lost part of a second', async () => {
  const { beginServerRead, noteServerDate, serverNow } = await import('../src/shared/api/serverClock');
  const note = (serverMs: number | null, took = 0) => {
    const started = beginServerRead();
    pass(took);
    noteServerDate(serverMs === null ? null : new Date(serverMs).toUTCString(), started);
  };
  note(null);
  expect(serverNow()).toBe(SERVER);
  note(SERVER, 8_000); // It may have been stamped at once or only just now: the later is assumed.
  expect(serverNow()).toBe(SERVER + 9_000);
  note(SERVER + 8_000); // Within the tolerance, so it stays.
  expect(serverNow()).toBe(SERVER + 9_000);
  pass(5_000);
  note(SERVER + 10_000); // Too far ahead now.
  expect(serverNow()).toBe(SERVER + 11_000);
  note(SERVER + 20_000); // Behind the server.
  expect(serverNow()).toBe(SERVER + 21_000);
});
