// @vitest-environment happy-dom
import { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { WebTerminal } from '../src/features/terminal/WebTerminal';
import { STARTING_ATTEMPTS, STARTING_RETRY_MS } from '../src/shared/api/terminalTicket';
import * as client from '../src/shared/api/client';

const refusal = (code: string, status: number, retryable: boolean) => new client.ApiError({
  type: 'about:blank', title: 'Refused', status, code, category: code.split('-')[0]!, detail: 'detail',
  retryable, traceId: 'a'.repeat(32), causeRef: null, evidenceId: null,
});
const starting = () => refusal('NODE-0030', 409, true);
const SESSION = '33333333-3333-4333-8333-333333333333';
const WORKSPACE = 'wsp_0123456789ABCDEFGHJKMNPQRS';
const ticket = () => ({
  ticket: 'b'.repeat(64), expiresAt: new Date(Date.now() + 30_000).toISOString(), sessionId: SESSION,
  websocketPath: `/v1/workspaces/${WORKSPACE}/terminals/${SESSION}`,
});

describe('a terminal opened before the device confirms the start', () => {
  let box: HTMLDivElement;
  let root: Root;
  const sockets: string[] = [];
  beforeEach(() => {
    (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
    vi.useFakeTimers();
    sockets.length = 0;
    vi.stubGlobal('WebSocket', class { static OPEN = 1; readyState = 0; constructor(url: string) { sockets.push(url); } send() {} close() {} });
    box = document.body.appendChild(document.createElement('div'));
    root = createRoot(box);
  });
  afterEach(async () => {
    await act(async () => root.unmount());
    box.remove();
    vi.useRealTimers();
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });
  const open = () => act(async () => root.render(
    <WebTerminal workspaceId={WORKSPACE} commandId="66666666-6666-4666-8666-666666666666" />));
  const wait = (ms: number) => act(async () => { await vi.advanceTimersByTimeAsync(ms); });
  const alert = () => box.querySelector('[data-testid="terminal-error-alert"]');

  it('asks for a new ticket by itself and connects once', async () => {
    const api = vi.spyOn(client, 'apiClient').mockRejectedValueOnce(starting()).mockRejectedValueOnce(starting())
      .mockImplementation(async () => ticket() as never);
    await open();
    expect(alert()).toBeNull();
    expect(box.textContent).toContain('기기에서 실행이 시작되는 중입니다');
    await wait(STARTING_RETRY_MS * 2);
    expect(api).toHaveBeenCalledTimes(3);
    expect(sockets).toHaveLength(1);
    expect(alert()).toBeNull();
  });

  it('stops after the fixed number of attempts and says why', async () => {
    const api = vi.spyOn(client, 'apiClient').mockImplementation(async () => { throw starting(); });
    await open();
    await wait(STARTING_RETRY_MS * STARTING_ATTEMPTS * 2);
    expect(api).toHaveBeenCalledTimes(STARTING_ATTEMPTS);
    expect(alert()?.textContent).toContain('시작됐다는 확인을 아직 받지 못했습니다');
    expect(box.textContent).not.toContain('보안 거부');
    expect(sockets).toHaveLength(0);
  });

  it.each([
    ['no permission or an ended Run', refusal('AUTH-0070', 403, false)],
    ['a withdrawn project grant', refusal('AUTH-0030', 403, false)],
    ['an attached terminal', refusal('RES-0007', 409, true)],
  ])('never repeats a refusal: %s', async (_name, error) => {
    const api = vi.spyOn(client, 'apiClient').mockRejectedValue(error);
    await open();
    await wait(STARTING_RETRY_MS * 5);
    expect(api).toHaveBeenCalledTimes(1);
    expect(alert()).not.toBeNull();
  });

  it('stops asking when a later answer is a refusal or the terminal closes', async () => {
    const api = vi.spyOn(client, 'apiClient').mockRejectedValueOnce(starting()).mockRejectedValue(refusal('AUTH-0070', 403, false));
    await open();
    await wait(STARTING_RETRY_MS * 5);
    expect(api).toHaveBeenCalledTimes(2);

    api.mockReset().mockImplementation(async () => { throw starting(); });
    await act(async () => root.unmount());
    root = createRoot(box);
    await open();
    await act(async () => root.unmount());
    await wait(STARTING_RETRY_MS * 5);
    expect(api).toHaveBeenCalledTimes(1);
    root = createRoot(box);
  });
});
