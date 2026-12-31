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
/** What opening the screen asked for. */
let opened: typeof requests;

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
const oneSecond = async () => {
  const wall = Date.now() + 1_000;
  pass(1_000, { wall: 0 });
  act(() => { vi.advanceTimersByTime(1_000); vi.setSystemTime(wall); });
};
const tenSeconds = async () => {
  for (let i = 0; i < 10; i += 1) await oneSecond();
  await settle();
};
const toOneMinute = async () => { for (let i = 0; i < 6; i += 1) await tenSeconds(); };
const windowSeen = async () => { act(() => { document.dispatchEvent(new Event('visibilitychange')); }); await settle(); };
const read = async () => {
  const { apiClient } = await import('../src/shared/api/client');
  return apiClient('/v1/projects').catch(() => {});
};
const open = async () => {
  const { ApprovalDetail } = await import('../src/features/approvals/ApprovalDetail');
  const { approveReviewed } = await import('../src/shared/api/approvalReview');
  const { decideApproval } = await import('../src/shared/api/kernelMutations');
  await act(async () => root.render(<ApprovalDetail approval={approval} currentUserId="reviewer" reviewedAction={shown}
    onApprove={async () => { await approveReviewed(approval, shown).catch(() => {}); }}
    onReject={async () => { await decideApproval(approval, 'reject').catch(() => {}); }} />));
  await settle();
  opened = requests;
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

it('is blocked when it first opens, and opens at once with a normal server', async () => {
  let release!: (r: Response) => void;
  answer = () => new Promise((r) => { release = r; });
  await open();
  expect(opened).toEqual([{ url: '/v1/projects/prj/approvals?limit=1', method: 'GET' }]);
  await expectBlocked();
  expect(vi.mocked(fetch).mock.calls[0][1]?.cache).toBe('no-store');
  await act(async () => { release(reply(server)); });
  await settle();
  expect([time(), words()]).toEqual(['02:00', '']);
  expect(button('승인 확정')!.disabled).toBe(false);
});

it.each([['no Date', async () => new Response('{}', { status: 200 })], ['only errors', async () => reply(server, 500)]])(
  'never takes the PC date for the server time when it has got %s', async (_name, bad) => {
    answer = bad as typeof answer;
    await read();
    await open();
    expect(words()).toBe(BLOCKED);
    await expectBlocked();
  });

it.each([['at first', false], ['after a sleep', true]])(
  'is not opened by the Date of an ordinary answer (%s)', async (_name, slept) => {
    if (slept) await open();
    answer = never;
    if (slept) { pass(100_000, { mono: 0 }); await nextTimer(); } else await open();
    await expectBlocked();
    answer = async () => reply(SERVER); // From before the sleep, as from a cache, though asked for only now.
    await act(async () => { await read(); });
    await expectBlocked();
    answer = async () => reply(server);
    await act(async () => { await read(); });
    await expectBlocked();
  });

it('is not turned back by an old Date in an ordinary answer', async () => {
  await open();
  await tenSeconds();
  expect(time()).toBe('01:50');
  answer = async () => reply(SERVER - 60_000);
  await act(async () => { await read(); });
  await oneSecond();
  expect(time()).toBe('01:49');
  expect(button('승인 확정')!.disabled).toBe(false);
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

it('stays blocked without any answer, says so after ten seconds, and tries again by itself', async () => {
  await open();
  answer = never;
  await windowSeen();
  expect([time(), words(), button('시간 다시 확인')]).toEqual([CHECKING, '', undefined]);
  await tenSeconds();
  expect(words()).toBe(BLOCKED);
  await expectBlocked();
  answer = async () => reply(server);
  for (let i = 0; i < 4; i += 1) await oneSecond();
  await expectBlocked();
  await oneSecond();
  await settle();
  expect([time(), words()]).toEqual(['01:45', '']);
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

it.each([['over', 120_000, '만료됨 (00:00)'], ['not over', 20_000, '01:40']])(
  'sends no decision when the time was put right before the challenge from before a sleep arrives (%s)', async (_name, slept, after) => {
    await open();
    let challenge!: (r: Response) => void;
    answer = (url) => (url.endsWith('/challenge') ? new Promise((r) => { challenge = r; }) : Promise.resolve(reply(server)));
    if (slept > 100_000) await toOneMinute();
    const stamped = server;
    await act(async () => { button('승인 확정')!.click(); });
    await settle();
    pass(slept, { mono: 0 });
    await nextTimer(); // Seen, asked and answered: the time is right again.
    expect(time()).toBe(after);
    await act(async () => { challenge(reply(stamped)); });
    await settle();
    const sent = vi.mocked(fetch).mock.calls.filter(([, init]) => init?.method === 'POST').map(([url]) => String(url));
    expect(sent).toEqual(['/v1/projects/prj/approvals/apr/challenge']);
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

const flash = () => (box.querySelector('.approval-time-left')!.children[1] as HTMLElement).style.animation;
const animation = (name: string) => act(() => {
  box.querySelector('.approval-time-left')!.children[1].dispatchEvent(new Event(`animation${name}`));
});

it('starts the warning exactly when 61 changes to 60', async () => {
  await open();
  for (let i = 0; i < 5; i += 1) await tenSeconds();
  for (let i = 0; i < 9; i += 1) { pass(1_000); await nextTimer(); vi.setSystemTime(server); }
  expect([time(), words(), flash()]).toEqual(['01:01', '', 'none']); // 61.000 seconds.
  pass(1);
  await nextTimer();
  expect([time(), words()]).toEqual(['01:00', '곧 만료됩니다']); // 60.999 seconds, shown as 60.
  expect(flash()).toContain('pulse 1s 5');
  expect(requests).toEqual([]);
});

it.each(['end', 'cancel'])('flashes once for one approval, however it stopped (%s)', async how => {
  await open();
  await toOneMinute();
  expect(flash()).toContain('pulse 1s 5');
  animation('start');
  expect(flash()).toContain('pulse 1s 5');
  animation(how);
  expect([flash(), words()]).toEqual(['none', '곧 만료됩니다']);
  await windowSeen(); // The time was in doubt in between.
  expect([flash(), words()]).toEqual(['none', '곧 만료됩니다']);
  act(() => root.unmount());
  root = createRoot(box);
  await open();
  expect([flash(), words()]).toEqual(['none', '곧 만료됩니다']);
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

it('takes a slow answer for no more than it proves, and lets an ordinary one only move the time on', async () => {
  const { beginServerRead, noteServerDate, serverNow, serverClockDoubt } = await import('../src/shared/api/serverClock');
  const note = (serverMs: number | null, { took = 0, asksTime = false } = {}) => {
    const started = beginServerRead(asksTime);
    pass(took);
    noteServerDate(serverMs === null ? null : new Date(serverMs).toUTCString(), started);
  };
  note(null, { asksTime: true });
  note(SERVER);
  expect(serverClockDoubt()).not.toBe(0);
  note(SERVER, { took: 8_000, asksTime: true }); // Stamped at once or only just now: the later is assumed.
  expect(serverClockDoubt()).toBe(0);
  expect(serverNow()).toBe(SERVER + 9_000);
  note(SERVER);
  note(SERVER, { asksTime: true });
  expect(serverNow()).toBe(SERVER + 9_000);
  note(SERVER + 20_000); // The server is further on.
  expect(serverNow()).toBe(SERVER + 21_000);
});
