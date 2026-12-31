// @vitest-environment happy-dom
import React, { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import type { ApprovalItem } from '../src/contracts/types';

const SERVER = Date.parse('2026-12-31T10:00:00Z');
const approval = {
  id: 'apr', projectId: 'prj', runId: 'run', requestedBy: 'someone', requiredApprovals: 2, status: 'pending',
  actionDigest: 'a'.repeat(64), boundRunVersion: 1, riskLevel: 'L2', command: 'x', policyReason: 'p',
  expiresAt: new Date(SERVER + 121_000).toISOString(),
} as ApprovalItem;
const shown = { approvalId: 'apr', projectId: 'prj', actionDigest: 'a'.repeat(64), runVersion: 1 };

let root: Root;
let box: HTMLDivElement;
let monotonic: number;
const time = () => box.querySelector('.approval-time-left')!.children[1].textContent;
const warning = () => box.querySelector('[data-testid="approval-expiry-warning"]')!.textContent;

/** A real response through the real client, so the header is read where the app reads it. */
const respond = async (serverMs: number, status = 200) => {
  vi.stubGlobal('fetch', vi.fn(async () => new Response('{}', {
    status, headers: { Date: new Date(serverMs).toUTCString(), 'Content-Type': 'application/json' },
  })));
  const { apiClient } = await import('../src/shared/api/client');
  await apiClient('/v1/projects').catch(() => {});
};
const open = async () => {
  const { ApprovalDetail } = await import('../src/features/approvals/ApprovalDetail');
  await act(async () => root.render(<ApprovalDetail approval={approval} currentUserId="reviewer"
    reviewedAction={shown} onApprove={async () => {}} onReject={async () => {}} />));
};

beforeEach(() => {
  (globalThis as any).IS_REACT_ACT_ENVIRONMENT = true;
  vi.resetModules();
  vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout', 'setInterval', 'clearInterval', 'Date'] });
  monotonic = 5_000;
  vi.spyOn(performance, 'now').mockImplementation(() => monotonic);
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

it.each([['an hour slow', -3_600_000], ['right', 0], ['an hour fast', 3_600_000]])(
  'counts by the server time when the PC clock is %s', async (_name, wrong) => {
    vi.setSystemTime(SERVER + wrong);
    await respond(SERVER);
    await open();
    expect(time()).toBe('02:00');
    const button = [...box.querySelectorAll('button')].find((b) => b.textContent?.includes('승인 확정'));
    expect(button?.disabled).toBe(false);
  });

it('shows the real time left as soon as the window is seen again after its timers stood still', async () => {
  vi.setSystemTime(SERVER);
  await respond(SERVER);
  await open();
  expect([time(), warning()]).toEqual(['02:00', '']);
  monotonic += 75_000; // No timer runs meanwhile.
  expect(time()).toBe('02:00');
  act(() => { document.dispatchEvent(new Event('visibilitychange')); });
  expect([time(), warning()]).toEqual(['00:45', '곧 만료됩니다']);
});

it('needs only one late timer to be right again, and expires on time', async () => {
  vi.setSystemTime(SERVER);
  await respond(SERVER);
  await open();
  monotonic += 100_000;
  act(() => { vi.advanceTimersToNextTimer(); });
  expect(time()).toBe('00:20');
  monotonic += 100_000;
  act(() => { vi.advanceTimersToNextTimer(); });
  expect(time()).toBe('만료됨 (00:00)');
  expect([...box.querySelectorAll('button')].every((b) => b.disabled)).toBe(true);
});

it('is not moved by a change of the PC clock while it is open', async () => {
  vi.setSystemTime(SERVER);
  await respond(SERVER);
  await open();
  vi.setSystemTime(SERVER + 86_400_000);
  monotonic += 10_000;
  act(() => { vi.advanceTimersToNextTimer(); });
  expect(time()).toBe('01:50');
});

it.each([200, 503])('corrects itself with the first response (%i) after a sleep that stopped the monotonic clock', async status => {
  vi.setSystemTime(SERVER);
  await respond(SERVER);
  await open();
  await respond(SERVER + 90_000, status);
  act(() => { vi.advanceTimersToNextTimer(); });
  expect([time(), warning()]).toEqual(['00:30', '곧 만료됩니다']);
});

it('does not jump for the lost part of a second, and ignores a missing or broken Date header', async () => {
  vi.setSystemTime(SERVER);
  const { noteServerDate, serverNow } = await import('../src/shared/api/serverClock');
  noteServerDate(null);
  noteServerDate('not a date');
  expect(serverNow()).toBe(SERVER);
  noteServerDate(new Date(SERVER).toUTCString());
  monotonic += 5_000;
  noteServerDate(new Date(SERVER + 6_000).toUTCString());
  noteServerDate(new Date(SERVER + 4_000).toUTCString());
  noteServerDate(undefined);
  expect(serverNow()).toBe(SERVER + 6_000);
});

it.each([['an hour slow', -3_600_000], ['an hour fast', 3_600_000]])(
  'lets a live approval be sent and stops an expired one when the PC clock is %s', async (_name, wrong) => {
    vi.setSystemTime(SERVER + wrong);
    await respond(SERVER);
    const { approveReviewed } = await import('../src/shared/api/approvalReview');
    const sent = vi.mocked(fetch);
    sent.mockClear();
    await approveReviewed(approval, shown).catch(() => {});
    expect(sent).toHaveBeenCalledTimes(1);
    monotonic += 121_000;
    await expect(approveReviewed(approval, shown)).rejects.toThrow('다시 검토');
    expect(sent).toHaveBeenCalledTimes(1);
  });
