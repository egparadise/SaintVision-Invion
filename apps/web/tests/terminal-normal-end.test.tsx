// @vitest-environment happy-dom
import { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { RunTerminal } from '../src/features/terminal/RunTerminal';
import { WebTerminal } from '../src/features/terminal/WebTerminal';
import * as client from '../src/shared/api/client';

const SESSION = '33333333-3333-4333-8333-333333333333';
const WORKSPACE = 'wsp_0123456789ABCDEFGHJKMNPQRS';
const COMMAND = '66666666-6666-4666-8666-666666666666';
const RUN = 'run_0123456789ABCDEFGHJKMNPQRS';
const receipt = (exitCode: number) => ({ processStarted: true, exitCode, reason: 'exited', finishedAt: '2026-12-31T00:00:00Z' });

class Socket {
  static OPEN = 1;
  static last: Socket;
  readyState = 1;
  onopen?: () => void; onmessage?: (e: { data: string }) => void;
  onclose?: (e: { code: number; reason: string; wasClean: boolean }) => void;
  constructor() { Socket.last = this; }
  send() {}
  close() {}
}

describe('how an open terminal ends', () => {
  let box: HTMLDivElement;
  let root: Root;
  let result: Record<string, unknown>;
  beforeEach(() => {
    (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
    vi.useFakeTimers();
    vi.stubGlobal('WebSocket', Socket);
    result = { runId: RUN, state: 'running', commandId: COMMAND, stopReceipt: null, output: null };
    vi.spyOn(client, 'apiClient').mockImplementation(async (path: string) => (path.endsWith('/result') ? result : {
      ticket: 'b'.repeat(64), expiresAt: new Date(Date.now() + 30_000).toISOString(), sessionId: SESSION,
      websocketPath: `/v1/workspaces/${WORKSPACE}/terminals/${SESSION}`,
    }) as never);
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
  const wait = (ms: number) => act(async () => { await vi.advanceTimersByTimeAsync(ms); });
  const at = (id: string) => box.querySelector(`[data-testid="${id}"]`);
  /** The last output and the close arrive together, as they do when a program prints and exits. */
  const end = (code: number) => act(async () => {
    Socket.last.onmessage!({ data: JSON.stringify({
      sessionId: SESSION, sequence: 0, cursor: 9, text: 'last line\n', outputMode: 'redacted-complete-lines' }) });
    Socket.last.onclose!({ code, reason: '', wasClean: true });
  });
  const open = async () => {
    await act(async () => root.render(<RunTerminal projectId="p" workspaceId={WORKSPACE} runId={RUN} />));
    await wait(0);
  };

  it.each([0, 3])('says the program ended with exit code %i and keeps its last output', async (exitCode) => {
    await open();
    await end(1000);
    expect(at('terminal-close-diagnostic')?.getAttribute('role')).toBe('status');
    expect(at('terminal-close-diagnostic')?.textContent).toContain('종료 코드를 서버에서 확인하는 중입니다.');
    expect(box.textContent).not.toContain('프로그램이 끝났습니다');
    // The Run can be over before its receipt arrives, so the exit code is read again.
    result = { ...result, state: exitCode ? 'failed' : 'succeeded' };
    await wait(5000);
    expect(at('terminal-close-diagnostic')?.textContent).toContain('종료 코드 미확인');
    result = { ...result, stopReceipt: receipt(exitCode) };
    await wait(5000);
    expect(at('terminal-close-diagnostic')?.textContent).toContain('프로그램이 끝났습니다');
    expect(at('terminal-close-diagnostic')?.textContent).toContain(`종료 코드 ${exitCode} `);
    expect(at('terminal-raw-stream')?.textContent).toContain('last line');
    expect(at('terminal-error-alert')).toBeNull();
    expect(box.textContent).not.toContain('인증 거부');
    expect((at('terminal-command-input') as HTMLInputElement).disabled).toBe(true);
    const reads = vi.mocked(client.apiClient).mock.calls.length;
    await wait(20000);
    expect(vi.mocked(client.apiClient).mock.calls).toHaveLength(reads);
  });

  it.each([[4403, '인증 거부 / 만료'], [1011, '마지막 출력이 빠졌을 수 있습니다']])(
    'still shows %i as a problem, also when the Run has ended', async (code, text) => {
      await open();
      await end(code);
      expect(at('terminal-close-diagnostic')?.textContent).not.toContain('이미 끝났습니다');
      result = { ...result, state: 'failed', stopReceipt: receipt(1) };
      await wait(5000);
      expect(at('terminal-close-diagnostic')?.getAttribute('role')).toBe('alert');
      expect(at('terminal-close-diagnostic')?.textContent).toContain('이미 끝났습니다. 종료 코드 1 ');
      expect(at('terminal-close-diagnostic')?.textContent).toContain(text);
      expect(at('terminal-error-alert')).not.toBeNull();
      expect(at('terminal-raw-stream')?.textContent).toContain('last line');
      expect(box.textContent).not.toContain('프로그램이 끝났습니다');
    });

  it.each([1000, 1011, 4403])('names a cancelled Run after a close with %i, but never hides a refusal', async (code) => {
    await open();
    await end(code);
    result = { ...result, state: 'cancelled', stopReceipt: { ...receipt(137), reason: 'cancelled' } };
    await wait(5000);
    const refused = code === 4403;
    expect(at('terminal-close-diagnostic')?.getAttribute('role')).toBe(refused ? 'alert' : 'status');
    expect(at('terminal-close-diagnostic')?.textContent).toContain(refused ? '인증 거부 / 만료' : '실행이 취소되었습니다');
    expect(at('terminal-close-diagnostic')?.textContent).toContain('멈춘 이유: 취소');
    expect(at('terminal-error-alert') !== null).toBe(refused);
    expect(at('terminal-raw-stream')?.textContent).toContain('last line');
    expect(box.textContent).not.toContain('프로그램이 끝났습니다');
  });

  it.each(['cancelled', 'recovering', 'verifying'])(
    'never says the program ended before the server said how a %s Run ended', async (next) => {
      await open();
      await end(1000);
      expect(at('terminal-close-diagnostic')?.textContent).toContain('터미널 연결이 닫혔습니다');
      expect(box.textContent).not.toContain('프로그램이 끝났습니다');
      result = { ...result, state: next };
      for (let read = 0; read < 3; read += 1) {
        await wait(5000);
        expect(box.textContent).not.toContain('프로그램이 끝났습니다');
      }
      expect(at('terminal-close-diagnostic')?.textContent).toContain(
        next === 'cancelled' ? '실행이 취소되었습니다' : '실행이 끝났는지와 종료 코드를 서버에서 확인하는 중입니다.');
    });

  it('points to the Run when it does not know which Run the command belongs to', async () => {
    await act(async () => root.render(<WebTerminal workspaceId={WORKSPACE} commandId={COMMAND} />));
    await wait(0);
    await end(1000);
    expect(at('terminal-close-diagnostic')?.textContent).toContain('종료 코드는 실행 상세에서 확인하세요.');
  });
});
