// @vitest-environment happy-dom
import React, { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { RunTimelineStreamPanel } from '../src/features/runs/RunTimelineStreamPanel';
import {
  clearAuthToken,
  onAuthSessionChange,
  setAuthToken,
  type AuthSessionState,
} from '../src/shared/api/client';

(globalThis as unknown as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

interface ControlledStream {
  response: Response;
  push: (chunk: string) => void;
  close: () => void;
}

function controlledSseResponse(): ControlledStream {
  const encoder = new TextEncoder();
  let ctrl!: ReadableStreamDefaultController<Uint8Array>;
  const stream = new ReadableStream<Uint8Array>({
    start(controller) {
      ctrl = controller;
    },
  });
  return {
    response: new Response(stream, {
      status: 200,
      headers: { 'Content-Type': 'text/event-stream' },
    }),
    push(chunk: string) {
      ctrl.enqueue(encoder.encode(chunk));
    },
    close() {
      try {
        ctrl.close();
      } catch {
        // already closed
      }
    },
  };
}

describe('RunTimelineStreamPanel same-run session teardown & re-acquisition', () => {
  let container: HTMLDivElement;
  let root: Root;

  beforeEach(() => {
    container = document.createElement('div');
    document.body.appendChild(container);
    root = createRoot(container);
  });

  afterEach(async () => {
    await act(async () => {
      root.unmount();
    });
    container.remove();
    clearAuthToken();
    vi.restoreAllMocks();
  });

  it('clears mounted panel rows on auth teardown, blocks late stale callbacks, and resumes cursorless on same-run token acquisition', async () => {
    setAuthToken('token-session-A');

    const seenHeaders: Array<Record<string, string>> = [];
    let streamA!: ControlledStream;
    let streamB!: ControlledStream;
    let call = 0;

    vi.spyOn(globalThis, 'fetch').mockImplementation(async (_input, init) => {
      call += 1;
      seenHeaders.push({ ...((init?.headers as Record<string, string>) || {}) });
      if (call === 1) {
        streamA = controlledSseResponse();
        return streamA.response;
      }
      streamB = controlledSseResponse();
      return streamB.response;
    });

    await act(async () => {
      root.render(<RunTimelineStreamPanel projectId="prj_01" runId="run_01" />);
    });

    await vi.waitFor(() => {
      expect(call).toBe(1);
    });
    expect(seenHeaders[0].Authorization).toBe('Bearer token-session-A');
    expect(seenHeaders[0]['Last-Event-ID']).toBeUndefined();

    // Session A delivers event #1
    await act(async () => {
      streamA.push(
        'id: ep1:run_01:1\nevent: inv.event\ndata: {"id":"ep1:run_01:1","eventId":"e1","eventType":"inv.run.created","runId":"run_01","sequence":1}\n\n',
      );
    });

    await vi.waitFor(() => {
      const items = container.querySelectorAll('[data-testid="run-timeline-event"]');
      expect(items).toHaveLength(1);
      expect(items[0].getAttribute('data-event-id')).toBe('ep1:run_01:1');
    });

    // Auth teardown while mounted on the SAME (projectId, runId) must immediately clear rows and go idle.
    await act(async () => {
      clearAuthToken();
    });

    await vi.waitFor(() => {
      expect(container.querySelectorAll('[data-testid="run-timeline-event"]')).toHaveLength(0);
      expect(container.querySelector('[data-testid="run-sse-status"]')?.getAttribute('data-sse-state')).toBe('idle');
    });

    // Late/stale chunk from session A arriving AFTER teardown MUST NOT repopulate the mounted panel!
    await act(async () => {
      streamA.push(
        'id: ep1:run_01:2\nevent: inv.event\ndata: {"id":"ep1:run_01:2","eventId":"e2","eventType":"inv.run.stale","runId":"run_01","sequence":2}\n\n',
      );
      streamA.close();
      await new Promise((r) => setTimeout(r, 25));
    });
    expect(container.querySelectorAll('[data-testid="run-timeline-event"]')).toHaveLength(0);

    // Acquiring a new token while STILL mounted on the SAME (projectId, runId) starts a fresh cursorless stream.
    await act(async () => {
      setAuthToken('token-session-B');
    });

    await vi.waitFor(() => {
      expect(call).toBe(2);
    });
    expect(seenHeaders[1].Authorization).toBe('Bearer token-session-B');
    expect(seenHeaders[1]['Last-Event-ID']).toBeUndefined();

    await act(async () => {
      streamB.push(
        'id: ep2:run_01:1\nevent: inv.event\ndata: {"id":"ep2:run_01:1","eventId":"e1b","eventType":"inv.run.created","runId":"run_01","sequence":1}\n\n',
      );
    });

    await vi.waitFor(() => {
      const items = container.querySelectorAll('[data-testid="run-timeline-event"]');
      expect(items).toHaveLength(1);
      expect(items[0].getAttribute('data-event-id')).toBe('ep2:run_01:1');
    });

    streamB.close();
  });

  it('starts streaming automatically when mounted without a token and token is later acquired on the same run', async () => {
    clearAuthToken();
    let stream!: ControlledStream;
    let call = 0;

    vi.spyOn(globalThis, 'fetch').mockImplementation(async () => {
      call += 1;
      stream = controlledSseResponse();
      return stream.response;
    });

    await act(async () => {
      root.render(<RunTimelineStreamPanel projectId="prj_01" runId="run_01" />);
    });

    expect(call).toBe(0);
    expect(container.querySelector('[data-testid="run-sse-status"]')?.getAttribute('data-sse-state')).toBe('idle');

    await act(async () => {
      setAuthToken('late-acquired-token');
    });

    await vi.waitFor(() => {
      expect(call).toBe(1);
    });

    await act(async () => {
      stream.push(
        'id: ep1:run_01:1\nevent: inv.event\ndata: {"id":"ep1:run_01:1","eventId":"e1","eventType":"inv.run.created","runId":"run_01","sequence":1}\n\n',
      );
    });

    await vi.waitFor(() => {
      expect(container.querySelectorAll('[data-testid="run-timeline-event"]')).toHaveLength(1);
    });

    stream.close();
  });

  it('handles in-place token replacement and logout on a mounted panel without leaking credentials in notifications', async () => {
    const synthTokenA = 'synthetic-panel-cred-alpha';
    const synthTokenB = 'synthetic-panel-cred-beta';

    const notifications: AuthSessionState[] = [];
    const unsubscribe = onAuthSessionChange((state) => {
      notifications.push(state);
    });

    setAuthToken(synthTokenA);

    const seenHeaders: Array<Record<string, string>> = [];
    let streamA!: ControlledStream;
    let streamB!: ControlledStream;
    let call = 0;

    vi.spyOn(globalThis, 'fetch').mockImplementation(async (_input, init) => {
      call += 1;
      seenHeaders.push({ ...((init?.headers as Record<string, string>) || {}) });
      if (call === 1) {
        streamA = controlledSseResponse();
        return streamA.response;
      }
      streamB = controlledSseResponse();
      return streamB.response;
    });

    try {
      await act(async () => {
        root.render(<RunTimelineStreamPanel projectId="prj_01" runId="run_01" />);
      });

      await vi.waitFor(() => {
        expect(call).toBe(1);
      });
      expect(seenHeaders[0].Authorization).toBe(`Bearer ${synthTokenA}`);
      expect(seenHeaders[0]['Last-Event-ID']).toBeUndefined();

      await act(async () => {
        streamA.push(
          'id: ep1:run_01:1\nevent: inv.event\ndata: {"id":"ep1:run_01:1","eventId":"e1","eventType":"inv.run.created","runId":"run_01","sequence":1}\n\n',
        );
      });
      await vi.waitFor(() => {
        expect(container.querySelectorAll('[data-testid="run-timeline-event"]')).toHaveLength(1);
      });

      // In-place token replacement (without separate logout call): clears old rows, blocks stale streamA chunks, reconnects cursorless.
      await act(async () => {
        setAuthToken(synthTokenB);
      });

      await vi.waitFor(() => {
        expect(call).toBe(2);
      });
      expect(seenHeaders[1].Authorization).toBe(`Bearer ${synthTokenB}`);
      expect(seenHeaders[1]['Last-Event-ID']).toBeUndefined();

      await act(async () => {
        streamA.push(
          'id: ep1:run_01:2\nevent: inv.event\ndata: {"id":"ep1:run_01:2","eventId":"e2","eventType":"inv.run.stale","runId":"run_01","sequence":2}\n\n',
        );
        streamA.close();
        await new Promise((r) => setTimeout(r, 25));
      });
      expect(container.querySelectorAll('[data-testid="run-timeline-event"]')).toHaveLength(0);

      await act(async () => {
        streamB.push(
          'id: ep2:run_01:1\nevent: inv.event\ndata: {"id":"ep2:run_01:1","eventId":"e1b","eventType":"inv.run.created","runId":"run_01","sequence":1}\n\n',
        );
      });
      await vi.waitFor(() => {
        const items = container.querySelectorAll('[data-testid="run-timeline-event"]');
        expect(items).toHaveLength(1);
        expect(items[0].getAttribute('data-event-id')).toBe('ep2:run_01:1');
      });

      // Logout via setAuthToken(null) clears mounted rows, goes idle, and blocks stale streamB chunks.
      await act(async () => {
        setAuthToken(null);
      });
      await vi.waitFor(() => {
        expect(container.querySelectorAll('[data-testid="run-timeline-event"]')).toHaveLength(0);
        expect(container.querySelector('[data-testid="run-sse-status"]')?.getAttribute('data-sse-state')).toBe('idle');
      });

      await act(async () => {
        streamB.push(
          'id: ep2:run_01:2\nevent: inv.event\ndata: {"id":"ep2:run_01:2","eventId":"e2b","eventType":"inv.run.stale","runId":"run_01","sequence":2}\n\n',
        );
        streamB.close();
        await new Promise((r) => setTimeout(r, 25));
      });
      expect(container.querySelectorAll('[data-testid="run-timeline-event"]')).toHaveLength(0);

      // Verify notifications observed acquisition, replacement, and logout using ONLY presence + monotonic epoch.
      expect(notifications).toHaveLength(3);
      expect(notifications.map((n) => n.authenticated)).toEqual([true, true, false]);
      expect(notifications[1].epoch).toBeGreaterThan(notifications[0].epoch);
      expect(notifications[2].epoch).toBeGreaterThan(notifications[1].epoch);
      const serialized = JSON.stringify(notifications);
      expect(serialized).not.toContain(synthTokenA);
      expect(serialized).not.toContain(synthTokenB);
      expect(serialized).not.toContain('synthetic-panel-cred');
    } finally {
      unsubscribe();
    }
  });
});
