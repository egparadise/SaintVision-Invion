// @vitest-environment happy-dom
import React, { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { TerminalSessionView } from '../src/features/desktop/TerminalSessionView';
import { WebTerminal } from '../src/features/terminal/WebTerminal';
import { ApiError } from '../src/shared/api/client';
import type { NodeItem, ProblemDetails } from '../src/contracts/types';

const WORKSPACE_ID = 'wsp_01JVFGM0500000000000000001';
const COMMAND_ID_1 = '22222222-2222-4222-8222-222222222222';
const COMMAND_ID_2 = '55555555-5555-4555-8555-555555555555';
const SESSION_ID_1 = '33333333-3333-4333-8333-333333333333';
const SESSION_ID_2 = '44444444-4444-4444-8444-444444444444';
const TICKET_1 = 'a'.repeat(64);
const TICKET_2 = 'b'.repeat(64);
const TRACE_ID = '0123456789abcdef0123456789abcdef';

const NODES: NodeItem[] = [
  {
    id: 'nod_01JVFGM0500000000000000001',
    hostname: 'Node-01-WinMain',
    ipAddress: '192.168.45.101',
    os: 'windows',
    role: 'worker',
    status: 'online',
    schedulable: true,
    observationOnly: false,
    cpuCoresTotal: 16,
    memoryTotalBytes: 64 * 1024 ** 3,
  },
  {
    id: 'nod_01JVFGM0500000000000000002',
    hostname: 'Node-02-LinuxGPU',
    ipAddress: '192.168.45.102',
    os: 'linux',
    role: 'worker',
    status: 'online',
    schedulable: true,
    observationOnly: false,
    cpuCoresTotal: 16,
    memoryTotalBytes: 64 * 1024 ** 3,
  },
  {
    id: 'nod_01JVFGM0500000000000000003',
    hostname: 'Node-04-Observer',
    ipAddress: '192.168.45.225',
    os: 'windows',
    role: 'observer',
    status: 'online',
    schedulable: false,
    observationOnly: true,
    cpuCoresTotal: 4,
    memoryTotalBytes: 8 * 1024 ** 3,
  },
];

function makeProblem(status: number, code: string, category: string, detail: string, retryable = false): ProblemDetails {
  return {
    type: 'about:blank',
    title: status === 409 ? 'Conflict' : status >= 500 ? 'Service Unavailable' : 'Forbidden',
    status,
    code,
    category,
    detail,
    retryable,
    traceId: TRACE_ID,
    causeRef: null,
    evidenceId: null,
  };
}

class ControllableWebSocket {
  static OPEN = 1;
  static CLOSED = 3;
  static instances: ControllableWebSocket[] = [];
  url: string;
  protocols?: string | string[];
  readyState = 1;
  onopen: (() => void) | null = null;
  onmessage: ((ev: { data: string }) => void) | null = null;
  onerror: (() => void) | null = null;
  onclose: ((ev: { code: number; reason: string; wasClean: boolean }) => void) | null = null;
  sentMessages: string[] = [];

  constructor(url: string, protocols?: string | string[]) {
    this.url = url;
    this.protocols = protocols;
    ControllableWebSocket.instances.push(this);
    queueMicrotask(() => {
      this.onopen?.();
    });
  }

  send(data: string): void {
    this.sentMessages.push(data);
  }

  emitServerMessage(payload: unknown): void {
    this.onmessage?.({ data: typeof payload === 'string' ? payload : JSON.stringify(payload) });
  }

  emitServerClose(code: number, reason = '', wasClean = false): void {
    this.readyState = ControllableWebSocket.CLOSED;
    this.onclose?.({ code, reason, wasClean });
  }

  close(): void {
    this.readyState = ControllableWebSocket.CLOSED;
    this.onclose?.({ code: 1000, reason: 'client-close', wasClean: true });
  }
}

function setInputValue(input: HTMLInputElement, value: string): void {
  const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')?.set;
  setter?.call(input, value);
  input.dispatchEvent(new Event('input', { bubbles: true }));
  input.dispatchEvent(new Event('change', { bubbles: true }));
}

describe('VF-GM-05 Terminal/IDE/PowerShell/Bash Session UX (Reconnect / Expiry / Permission)', () => {
  let container: HTMLDivElement;
  let root: Root;
  let originalFetch: typeof globalThis.fetch;
  let originalWs: typeof globalThis.WebSocket;

  beforeEach(() => {
    (globalThis as unknown as { IS_REACT_ACT_ENVIRONMENT: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
    container = document.createElement('div');
    document.body.appendChild(container);
    root = createRoot(container);
    originalFetch = globalThis.fetch;
    originalWs = globalThis.WebSocket;
    ControllableWebSocket.instances = [];
    globalThis.WebSocket = ControllableWebSocket as unknown as typeof WebSocket;
  });

  afterEach(async () => {
    globalThis.fetch = originalFetch;
    globalThis.WebSocket = originalWs;
    await act(async () => {
      root.unmount();
    });
    container.remove();
    vi.useRealTimers();
    vi.restoreAllMocks();
  });

  it('handles canonical TerminalBrowserOutput, canonical TerminalFrameInput, and WebSocket 4403 -> reconnect recovery', async () => {
    let ticketCalls = 0;
    globalThis.fetch = vi.fn().mockImplementation((url: string) => {
      expect(url).toBe(`/v1/workspaces/${WORKSPACE_ID}/terminal-tickets`);
      ticketCalls += 1;
      const ticket = ticketCalls === 1 ? TICKET_1 : TICKET_2;
      const sessionId = ticketCalls === 1 ? SESSION_ID_1 : SESSION_ID_2;
      const expiresAt = new Date(Date.now() + 30_000).toISOString();
      return Promise.resolve(
        new Response(
          JSON.stringify({
            ticket,
            expiresAt,
            sessionId,
            websocketPath: `/v1/workspaces/${WORKSPACE_ID}/terminals/${sessionId}`,
          }),
          { status: 201, headers: { 'Content-Type': 'application/json' } }
        )
      );
    });

    await act(async () => {
      root.render(<WebTerminal workspaceId={WORKSPACE_ID} commandId={COMMAND_ID_1} />);
      await new Promise((r) => setTimeout(r, 40));
    });

    expect(ticketCalls).toBe(1);
    const ws1 = ControllableWebSocket.instances[0];
    expect(ws1.protocols).toEqual(['inv-terminal-v1']);
    expect(JSON.parse(ws1.sentMessages[0])).toEqual({ ticket: TICKET_1 });

    // Server emits canonical TerminalBrowserOutput
    await act(async () => {
      ws1.emitServerMessage({
        sessionId: SESSION_ID_1,
        sequence: 0,
        cursor: 24,
        text: 'PS C:\\workspace> ready\n',
        outputMode: 'redacted-complete-lines',
      });
    });

    expect(container.textContent).toContain('PS C:\\workspace> ready');
    expect(container.querySelector('[data-testid="terminal-pty-telemetry"]')?.textContent).toContain(
      'mode=redacted-complete-lines · cursor=24 · seq=0'
    );
    expect(container.querySelector('[data-testid="terminal-ticket-ttl-status"]')?.textContent).toContain('잔여');

    // Submit command -> canonical TerminalFrameInput carrying acknowledged cursor=24
    const cmdInput = container.querySelector<HTMLInputElement>('[data-testid="terminal-command-input"]')!;
    const cmdForm = container.querySelector<HTMLFormElement>('[data-testid="terminal-command-form"]')!;
    await act(async () => {
      setInputValue(cmdInput, 'Get-Location');
      cmdForm.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));
    });
    const sentFrame = JSON.parse(ws1.sentMessages[1]);
    expect(sentFrame.operation).toBe('input');
    expect(sentFrame.cursor).toBe(24);
    expect(sentFrame.sequence).toBe(1);
    expect(sentFrame.nonce).toMatch(/^[0-9a-f]{64}$/);
    expect(atob(sentFrame.dataBase64)).toBe('Get-Location\r');

    // Server closes with 4403 (expired / permission revoked)
    await act(async () => {
      ws1.emitServerClose(4403, 'ticket-expired', false);
    });

    expect(container.querySelector('[data-testid="terminal-connection-status"]')?.textContent).toBe('(error)');
    expect(container.querySelector('[data-testid="terminal-close-diagnostic"]')?.getAttribute('role')).toBe('alert');
    expect(container.querySelector('[data-testid="terminal-close-diagnostic"]')?.textContent).toContain('WebSocket 4403');

    // Reconnect via diagnostic reconnect button -> fresh ticket & clean recovery
    await act(async () => {
      container.querySelector<HTMLButtonElement>('[data-testid="terminal-close-reconnect-btn"]')!.click();
      await new Promise((r) => setTimeout(r, 40));
    });

    expect(ticketCalls).toBe(2);
    const ws2 = ControllableWebSocket.instances[1];
    expect(JSON.parse(ws2.sentMessages[0])).toEqual({ ticket: TICKET_2 });
    expect(container.querySelector('[data-testid="terminal-connection-status"]')?.textContent).toBe('(connected)');
    expect(container.querySelector('[data-testid="terminal-close-diagnostic"]')).toBeNull();
    // Zero credential leak in DOM
    expect(container.textContent).not.toContain(TICKET_1);
    expect(container.textContent).not.toContain(TICKET_2);
  });

  it('transitions to expired alert when live ticket TTL elapses and recovers via fresh ticket reconnect', async () => {
    let call = 0;
    globalThis.fetch = vi.fn().mockImplementation(() => {
      call += 1;
      const ttlMs = call === 1 ? 350 : 30_000;
      const sessionId = call === 1 ? SESSION_ID_1 : SESSION_ID_2;
      const ticket = call === 1 ? TICKET_1 : TICKET_2;
      return Promise.resolve(
        new Response(
          JSON.stringify({
            ticket,
            expiresAt: new Date(Date.now() + ttlMs).toISOString(),
            sessionId,
            websocketPath: `/v1/workspaces/${WORKSPACE_ID}/terminals/${sessionId}`,
          }),
          { status: 201, headers: { 'Content-Type': 'application/json' } }
        )
      );
    });

    await act(async () => {
      root.render(<WebTerminal workspaceId={WORKSPACE_ID} commandId={COMMAND_ID_1} />);
      await new Promise((r) => setTimeout(r, 60));
    });
    expect(container.querySelector('[data-testid="terminal-connection-status"]')?.textContent).toBe('(connected)');

    // Wait for short 350ms ticket TTL to expire
    await act(async () => {
      await new Promise((r) => setTimeout(r, 600));
    });

    const expAlert = container.querySelector('[data-testid="terminal-ticket-expired-alert"]');
    expect(expAlert).not.toBeNull();
    expect(expAlert?.getAttribute('role')).toBe('alert');
    expect(container.querySelector('[data-testid="terminal-connection-status"]')?.textContent).toBe('(disconnected)');

    // Reconnect with fresh ticket clears expired alert
    await act(async () => {
      container.querySelector<HTMLButtonElement>('[data-testid="terminal-expired-reconnect-btn"]')!.click();
      await new Promise((r) => setTimeout(r, 60));
    });
    expect(call).toBe(2);
    expect(container.querySelector('[data-testid="terminal-ticket-expired-alert"]')).toBeNull();
    expect(container.querySelector('[data-testid="terminal-connection-status"]')?.textContent).toBe('(connected)');
  });

  it('surfaces canonical ApiError codes (AUTH-0030, RES-0007, AUTH-0070) fail-closed and clears stale session on 403', async () => {
    let call = 0;
    globalThis.fetch = vi.fn().mockImplementation(() => {
      call += 1;
      if (call === 1) {
        return Promise.resolve(
          new Response(
            JSON.stringify({
              ticket: TICKET_1,
              expiresAt: new Date(Date.now() + 30_000).toISOString(),
              sessionId: SESSION_ID_1,
              websocketPath: `/v1/workspaces/${WORKSPACE_ID}/terminals/${SESSION_ID_1}`,
            }),
            { status: 201, headers: { 'Content-Type': 'application/json' } }
          )
        );
      }
      if (call === 2) {
        return Promise.resolve(
          new Response(
            JSON.stringify(makeProblem(409, 'RES-0007', 'RES', 'A terminal attachment is already active', true)),
            { status: 409, headers: { 'Content-Type': 'application/problem+json' } }
          )
        );
      }
      return Promise.resolve(
        new Response(
          JSON.stringify(makeProblem(403, 'AUTH-0030', 'AUTH', 'Current project Node membership required', false)),
          { status: 403, headers: { 'Content-Type': 'application/problem+json' } }
        )
      );
    });

    await act(async () => {
      root.render(<WebTerminal workspaceId={WORKSPACE_ID} commandId={COMMAND_ID_1} />);
      await new Promise((r) => setTimeout(r, 40));
    });
    expect(container.querySelector('[data-testid="terminal-session-id"]')?.textContent).toContain(SESSION_ID_1);

    // 409 RES-0007 conflict
    await act(async () => {
      container.querySelector<HTMLButtonElement>('[data-testid="terminal-reconnect-btn"]')!.click();
      await new Promise((r) => setTimeout(r, 40));
    });
    expect(container.querySelector('[data-testid="terminal-error-alert"]')?.textContent).toContain('RES-0007');

    // 403 AUTH-0030 permission revoked -> clears stale sessionId fail-closed
    await act(async () => {
      container.querySelector<HTMLButtonElement>('[data-testid="terminal-error-retry-btn"]')!.click();
      await new Promise((r) => setTimeout(r, 40));
    });
    expect(container.querySelector('[data-testid="terminal-error-alert"]')?.textContent).toContain('AUTH-0030');
    expect(container.querySelector('[data-testid="terminal-session-id"]')?.textContent).toContain('미발급');
    expect(new ApiError(makeProblem(403, 'AUTH-0030', 'AUTH', 'revoked')).problem.code).toBe('AUTH-0030');
  });

  it('syncs async loaded nodes/workspaceId and avoids partial-keystroke ticket POSTs during character-by-character UUID typing', async () => {
    const ticketBodies: string[] = [];
    globalThis.fetch = vi.fn().mockImplementation((_url: string, init?: RequestInit) => {
      ticketBodies.push(String(init?.body || ''));
      return Promise.resolve(
        new Response(
          JSON.stringify({
            ticket: TICKET_1,
            expiresAt: new Date(Date.now() + 30_000).toISOString(),
            sessionId: SESSION_ID_1,
            websocketPath: `/v1/workspaces/${WORKSPACE_ID}/terminals/${SESSION_ID_1}`,
          }),
          { status: 201, headers: { 'Content-Type': 'application/json' } }
        )
      );
    });

    // Mount initially with empty nodes and empty workspaceId (mirrors real DesktopShell async boot)
    await act(async () => {
      root.render(<TerminalSessionView nodes={[]} defaultWorkspaceId="" projectId="prj_01" />);
    });
    expect(container.querySelector('[data-testid="terminal-empty-nodes-notice"]')).not.toBeNull();

    // Async arrival of nodes and workspaceId
    await act(async () => {
      root.render(
        <TerminalSessionView
          nodes={NODES}
          defaultNodeId={NODES[0].id}
          defaultWorkspaceId={WORKSPACE_ID}
          projectId="prj_01"
        />
      );
    });
    expect(container.querySelector('[data-testid="active-shell-type"]')?.textContent).toBe('POWERSHELL');

    // Switching to IDE mode MUST work after async node load (was previously broken when sessions stayed [])
    await act(async () => {
      container.querySelector<HTMLButtonElement>('[data-testid="switch-mode-btn"]')!.click();
    });
    expect(container.querySelector('[data-testid="active-ide-container"]')).not.toBeNull();

    // Switch back to PTY Terminal mode
    await act(async () => {
      container.querySelector<HTMLButtonElement>('[data-testid="switch-mode-btn"]')!.click();
    });
    expect(container.querySelector('[data-testid="active-terminal-container"]')).not.toBeNull();

    // Type COMMAND_ID_2 one character at a time -> ZERO premature partial-UUID ticket POSTs
    const input = container.querySelector<HTMLInputElement>('[data-testid="terminal-command-id-input"]')!;
    let acc = '';
    for (let i = 0; i < COMMAND_ID_2.length - 1; i += 1) {
      acc += COMMAND_ID_2[i];
      await act(async () => {
        setInputValue(input, acc);
      });
    }
    expect(ticketBodies.length).toBe(0);

    // Final character completes canonical UUID -> triggers exactly ONE POST with full UUID
    await act(async () => {
      setInputValue(input, COMMAND_ID_2);
      await new Promise((r) => setTimeout(r, 40));
    });
    expect(ticketBodies).toEqual([JSON.stringify({ commandId: COMMAND_ID_2 })]);
  });
});
