import { describe, it, expect, vi, afterEach } from 'vitest';
import { RingBuffer, SseStreamManager } from '../src/shared/realtime/sse-client';
import { parseRunTimelineEvent } from '../src/features/runs/RunTimelineStreamPanel';
import {
  clearAuthToken,
  getAuthSessionState,
  onAuthSessionChange,
  onAuthTeardown,
  setAuthToken,
  type AuthSessionState,
} from '../src/shared/api/client';

function sseResponse(
  chunks: string[],
  status = 200,
  headers: Record<string, string> = { 'Content-Type': 'text/event-stream' },
): Response {
  const encoder = new TextEncoder();
  const stream = new ReadableStream<Uint8Array>({
    start(controller) {
      for (const chunk of chunks) {
        controller.enqueue(encoder.encode(chunk));
      }
      controller.close();
    },
  });
  return new Response(stream, { status, headers });
}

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

describe('S01-FE: SSE Real-Time Stream Manager & Deduplication', () => {
  afterEach(() => {
    vi.restoreAllMocks();
    vi.useRealTimers();
    clearAuthToken();
  });

  describe('RingBuffer Data Structure', () => {
    it('maintains insertion order and bounds capacity to maxSize', () => {
      const buffer = new RingBuffer<string>(3);

      buffer.add('evt_01');
      buffer.add('evt_02');
      buffer.add('evt_03');

      expect(buffer.has('evt_01')).toBe(true);
      expect(buffer.has('evt_02')).toBe(true);
      expect(buffer.has('evt_03')).toBe(true);

      // Adding 4th item should evict oldest (evt_01)
      buffer.add('evt_04');
      expect(buffer.has('evt_01')).toBe(false);
      expect(buffer.has('evt_02')).toBe(true);
      expect(buffer.has('evt_03')).toBe(true);
      expect(buffer.has('evt_04')).toBe(true);
    });

    it('does not duplicate existing items in buffer', () => {
      const buffer = new RingBuffer<string>(5);
      buffer.add('evt_dup');
      buffer.add('evt_dup');

      expect(buffer.has('evt_dup')).toBe(true);
    });

    it('clears all items cleanly', () => {
      const buffer = new RingBuffer<string>(5);
      buffer.add('evt_01');
      buffer.clear();

      expect(buffer.has('evt_01')).toBe(false);
    });
  });

  describe('SseStreamManager Event Parsing & Deduplication', () => {
    it('subscribes, parses SSE block, and invokes registered handler', () => {
      const manager = new SseStreamManager('/v1/projects/prj_01JABCDE/runs/run_01JSHARD_01/events');
      const handler = vi.fn();

      const unsubscribe = manager.on('heartbeat', handler);

      // Test parsing standard SSE block
      const block = 'id: evt_101\nevent: heartbeat\ndata: {"activeNodes": 5}\n';
      (manager as unknown as { parseBlock: (b: string) => boolean }).parseBlock(block);

      expect(handler).toHaveBeenCalledTimes(1);
      expect(handler).toHaveBeenCalledWith({
        id: 'evt_101',
        event: 'heartbeat',
        data: { activeNodes: 5 },
      });

      // Unsubscribe
      unsubscribe();

      const nextBlock = 'id: evt_102\nevent: heartbeat\ndata: {"activeNodes": 5}\n';
      (manager as unknown as { parseBlock: (b: string) => boolean }).parseBlock(nextBlock);

      // Handler should not be called again after unsubscribe
      expect(handler).toHaveBeenCalledTimes(1);
    });

    it('drops duplicate event IDs using the ring buffer', () => {
      const manager = new SseStreamManager('/v1/projects/prj_01JABCDE/runs/run_01JSHARD_01/events');
      const handler = vi.fn();

      manager.on('status_update', handler);

      const block1 = 'id: evt_unique_1\nevent: status_update\ndata: {"status": "running"}\n';
      (manager as unknown as { parseBlock: (b: string) => boolean }).parseBlock(block1);
      expect(handler).toHaveBeenCalledTimes(1);

      // Duplicate delivery with same event ID
      (manager as unknown as { parseBlock: (b: string) => boolean }).parseBlock(block1);
      // Should still be called only once
      expect(handler).toHaveBeenCalledTimes(1);
    });

    it('cleans up resources upon stop', () => {
      const manager = new SseStreamManager('/v1/projects/prj_01JABCDE/runs/run_01JSHARD_01/events');
      manager.stop();
      expect((manager as unknown as { isClosed: boolean }).isClosed).toBe(true);
    });

    it('attaches Bearer token, reconnects after clean EOF with Last-Event-ID, and drops replayed wire duplicates', async () => {
      setAuthToken('test-bearer-token');
      const seenHeaders: Array<Record<string, string>> = [];
      let call = 0;

      const fetchMock = vi.spyOn(globalThis, 'fetch').mockImplementation(async (_input, init) => {
        call += 1;
        seenHeaders.push({ ...((init?.headers as Record<string, string>) || {}) });
        if (call === 1) {
          return sseResponse([
            'id: epoch1:run_01:1\nevent: inv.event\ndata: {"id":"epoch1:run_01:1","eventId":"e1","eventType":"inv.run.created","runId":"run_01","sequence":1}\n\n',
            'id: epoch1:run_01:2\nevent: inv.event\ndata: {"id":"epoch1:run_01:2","eventId":"e2","eventType":"inv.approval.requested","runId":"run_01","sequence":2}\n\n',
            ': reconnect\n\n',
          ]);
        }
        return sseResponse([
          // Replayed duplicate of seq 2 followed by new seq 3
          'id: epoch1:run_01:2\nevent: inv.event\ndata: {"id":"epoch1:run_01:2","eventId":"e2","eventType":"inv.approval.requested","runId":"run_01","sequence":2}\n\n',
          'id: epoch1:run_01:3\nevent: inv.event\ndata: {"id":"epoch1:run_01:3","eventId":"e3","eventType":"inv.run.cancelled","runId":"run_01","sequence":3}\n\n',
        ]);
      });

      const received: string[] = [];
      const manager = new SseStreamManager('/v1/projects/prj_01/runs/run_01/events', {
        baseReconnectDelayMs: 5,
        maxJitterMs: 0,
      });

      manager.on('inv.event', (ev) => {
        received.push(ev.id);
        if (ev.id === 'epoch1:run_01:3') {
          manager.stop();
        }
      });

      manager.start();
      await vi.waitFor(() => {
        expect(received).toEqual(['epoch1:run_01:1', 'epoch1:run_01:2', 'epoch1:run_01:3']);
      });

      expect(fetchMock).toHaveBeenCalledTimes(2);
      expect(seenHeaders[0].Authorization).toBe('Bearer test-bearer-token');
      expect(seenHeaders[0]['Last-Event-ID']).toBeUndefined();
      expect(seenHeaders[1].Authorization).toBe('Bearer test-bearer-token');
      expect(seenHeaders[1]['Last-Event-ID']).toBe('epoch1:run_01:2');
      expect(manager.getLastEventId()).toBe('epoch1:run_01:3');
    });

    it('discards unterminated/truncated and unaccepted frames without advancing cursor or dedup, and accepts complete replay', async () => {
      setAuthToken('test-bearer-token');
      const seenHeaders: Array<Record<string, string>> = [];
      let call = 0;

      vi.spyOn(globalThis, 'fetch').mockImplementation(async (_input, init) => {
        call += 1;
        seenHeaders.push({ ...((init?.headers as Record<string, string>) || {}) });
        if (call === 1) {
          return sseResponse([
            // Complete event 1
            'id: epoch1:run_01:1\nevent: inv.event\ndata: {"id":"epoch1:run_01:1","eventId":"e1","eventType":"inv.run.created","runId":"run_01","sequence":1}\n\n',
            // Terminated event 2 with malformed JSON -> must NOT advance cursor/dedup
            'id: epoch1:run_01:2\nevent: inv.event\ndata: {"id":"epoch1:run_01:2",broken\n\n',
            // Terminated event 2b rejected by acceptEvent -> must NOT advance cursor/dedup
            'id: epoch1:run_01:2b\nevent: inv.event\ndata: {"id":"epoch1:run_01:2b","eventId":"e2b","eventType":"inv.run.created","runId":"other_run","sequence":2}\n\n',
            // Unterminated truncated frame for event 3 (no blank-line delimiter before EOF)
            'id: epoch1:run_01:3\nevent: inv.event\ndata: {"id":"epoch1:run_01:3","eventId":"e3"',
          ]);
        }
        return sseResponse([
          // Explicit complete replays of 2 and 3 must be accepted and delivered!
          'id: epoch1:run_01:2\nevent: inv.event\ndata: {"id":"epoch1:run_01:2","eventId":"e2","eventType":"inv.approval.requested","runId":"run_01","sequence":2}\n\n',
          'id: epoch1:run_01:3\nevent: inv.event\ndata: {"id":"epoch1:run_01:3","eventId":"e3","eventType":"inv.run.cancelled","runId":"run_01","sequence":3}\n\n',
        ]);
      });

      const received: string[] = [];
      const manager = new SseStreamManager('/v1/projects/prj_01/runs/run_01/events', {
        baseReconnectDelayMs: 5,
        maxJitterMs: 0,
        acceptEvent: (ev) => parseRunTimelineEvent(ev, 'run_01') !== null,
      });

      manager.on('inv.event', (ev) => {
        received.push(ev.id);
        if (ev.id === 'epoch1:run_01:3') {
          manager.stop();
        }
      });

      manager.start();
      await vi.waitFor(() => {
        expect(received).toEqual(['epoch1:run_01:1', 'epoch1:run_01:2', 'epoch1:run_01:3']);
      });

      // Reconnect after malformed/unterminated frames MUST carry only the last accepted ID (:1).
      expect(seenHeaders[1]['Last-Event-ID']).toBe('epoch1:run_01:1');
      expect(manager.getLastEventId()).toBe('epoch1:run_01:3');
    });

    it('clears cursor, dedup state, and pending timers on auth teardown, blocks late chunks, and restarts cursorless', async () => {
      setAuthToken('session-token-A');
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

      const received: string[] = [];
      const authResets = vi.fn();
      const manager = new SseStreamManager('/v1/projects/prj_01/runs/run_01/events', {
        baseReconnectDelayMs: 5,
        maxJitterMs: 0,
        onAuthReset: authResets,
      });

      manager.on('inv.event', (ev) => {
        received.push(ev.id);
      });

      manager.start();
      await vi.waitFor(() => {
        expect(call).toBe(1);
      });

      streamA.push(
        'id: epoch1:run_01:1\nevent: inv.event\ndata: {"id":"epoch1:run_01:1","eventId":"e1","eventType":"inv.run.created","runId":"run_01","sequence":1}\n\n',
      );
      await vi.waitFor(() => {
        expect(received).toEqual(['epoch1:run_01:1']);
      });
      expect(manager.getLastEventId()).toBe('epoch1:run_01:1');

      // Auth teardown clears manager cursor, dedup state, and blocks late chunks from streamA.
      clearAuthToken();
      expect(authResets).toHaveBeenCalledTimes(1);
      expect(manager.getLastEventId()).toBeNull();

      // Push a stale event on streamA after teardown: must be ignored!
      streamA.push(
        'id: epoch1:run_01:2\nevent: inv.event\ndata: {"id":"epoch1:run_01:2","eventId":"e2","eventType":"inv.run.stale","runId":"run_01","sequence":2}\n\n',
      );
      streamA.close();
      await new Promise((r) => setTimeout(r, 20));
      expect(received).toEqual(['epoch1:run_01:1']);
      expect(manager.getLastEventId()).toBeNull();

      // Re-acquiring auth and restarting the SAME manager starts cursorless and accepts :1 fresh.
      setAuthToken('session-token-B');
      manager.start();
      await vi.waitFor(() => {
        expect(call).toBe(2);
      });
      expect(seenHeaders[1].Authorization).toBe('Bearer session-token-B');
      expect(seenHeaders[1]['Last-Event-ID']).toBeUndefined();

      streamB.push(
        'id: epoch1:run_01:1\nevent: inv.event\ndata: {"id":"epoch1:run_01:1","eventId":"e1","eventType":"inv.run.created","runId":"run_01","sequence":1}\n\n',
      );
      await vi.waitFor(() => {
        expect(received).toEqual(['epoch1:run_01:1', 'epoch1:run_01:1']);
      });
      manager.stop();
      streamB.close();
    });

    it('applies bounded increasing backoff across repeated immediate HTTP 200 EOFs, resets after healthy rotation, and cancels cleanly', async () => {
      vi.useFakeTimers();
      setAuthToken('test-bearer-token');

      const scheduledDelays: number[] = [];
      const realSetTimeout = globalThis.setTimeout;
      vi.spyOn(globalThis, 'setTimeout').mockImplementation(((
        fn: (...args: unknown[]) => void,
        delay?: number,
        ...args: unknown[]
      ) => {
        if (typeof delay === 'number' && delay >= 1000) {
          scheduledDelays.push(delay);
        }
        return realSetTimeout(fn, delay, ...args);
      }) as typeof setTimeout);

      let call = 0;
      let healthyStream!: ControlledStream;

      const fetchMock = vi.spyOn(globalThis, 'fetch').mockImplementation(async () => {
        call += 1;
        // Calls 1..7: immediate premature HTTP 200 EOFs with zero accepted events
        if (call <= 7) {
          return sseResponse([': keepalive\n\n']);
        }
        // Call 8: healthy long-lived stream (>= 10,000ms) followed by normal rotation EOF
        if (call === 8) {
          healthyStream = controlledSseResponse();
          return healthyStream.response;
        }
        // Call 9: stays open until cancelled
        return controlledSseResponse().response;
      });

      const manager = new SseStreamManager('/v1/projects/prj_01/runs/run_01/events', {
        baseReconnectDelayMs: 1000,
        maxReconnectDelayMs: 30000,
        maxJitterMs: 0,
        healthyStreamDurationMs: 10000,
      });

      manager.start();

      // Step through 7 immediate EOFs: delays must grow 1000, 2000, 4000, 8000, 16000, 30000, 30000.
      const expectedDelays = [1000, 2000, 4000, 8000, 16000, 30000, 30000];
      for (const expected of expectedDelays) {
        await vi.waitFor(() => {
          expect(scheduledDelays.length).toBeGreaterThan(0);
        });
        await vi.advanceTimersByTimeAsync(expected);
      }

      expect(scheduledDelays.slice(0, 7)).toEqual(expectedDelays);
      expect(call).toBe(8);

      // Healthy stream stays open 12s before normal rotation EOF -> backoff resets to 1000ms.
      await vi.advanceTimersByTimeAsync(12000);
      healthyStream.push(': reconnect\n\n');
      healthyStream.close();
      await vi.waitFor(() => {
        expect(scheduledDelays.length).toBe(8);
      });
      expect(scheduledDelays[7]).toBe(1000);

      // Cancellation while reconnect timer is pending stops all future fetches.
      manager.stop();
      const countAtStop = fetchMock.mock.calls.length;
      await vi.advanceTimersByTimeAsync(60000);
      expect(fetchMock).toHaveBeenCalledTimes(countAtStop);
    });

    it('surfaces non-retryable 409 STREAM-0001 and stops reconnecting', async () => {
      setAuthToken('test-bearer-token');
      const fetchMock = vi.spyOn(globalThis, 'fetch').mockResolvedValue(
        new Response(JSON.stringify({ code: 'STREAM-0001', detail: 'Event cursor is ahead of this Run' }), {
          status: 409,
          headers: { 'Content-Type': 'application/problem+json' },
        }),
      );

      const errors: Array<{ status?: number; code?: string; retryable: boolean }> = [];
      const states: string[] = [];
      const manager = new SseStreamManager('/v1/projects/prj_01/runs/run_01/events', {
        baseReconnectDelayMs: 5,
        maxJitterMs: 0,
        onError: (err) => errors.push(err),
        onStateChange: (state) => states.push(state),
      });

      manager.start();
      await vi.waitFor(() => {
        expect(errors).toHaveLength(1);
      });
      expect(errors[0]).toMatchObject({ status: 409, code: 'STREAM-0001', retryable: false });
      expect(states).toContain('error');
      expect(fetchMock).toHaveBeenCalledTimes(1);
    });

    it('validates canonical ControlPlane.events payload in parseRunTimelineEvent', () => {
      expect(
        parseRunTimelineEvent(
          {
            id: 'ep1:run_1:2',
            event: 'inv.event',
            data: { id: 'ep1:run_1:2', eventId: 'u-2', eventType: 'inv.run.created', runId: 'run_1', sequence: 2 },
          },
          'run_1',
        ),
      ).toEqual({
        id: 'ep1:run_1:2',
        eventId: 'u-2',
        eventType: 'inv.run.created',
        runId: 'run_1',
        sequence: 2,
      });

      // Mismatched runId or non-integer sequence is rejected
      expect(
        parseRunTimelineEvent(
          {
            id: 'ep1:run_other:2',
            event: 'inv.event',
            data: { id: 'ep1:run_other:2', eventId: 'u-2', eventType: 'inv.run.created', runId: 'run_other', sequence: 2 },
          },
          'run_1',
        ),
      ).toBeNull();
    });

    it('resets cursor and dedup state on in-place token replacement while active and while stopped', async () => {
      const synthA = 'synthetic-sse-cred-alpha';
      const synthB = 'synthetic-sse-cred-beta';
      const synthC = 'synthetic-sse-cred-gamma';
      setAuthToken(synthA);

      const seenHeaders: Array<Record<string, string>> = [];
      let streamA!: ControlledStream;
      let streamB!: ControlledStream;
      let streamC!: ControlledStream;
      let call = 0;

      vi.spyOn(globalThis, 'fetch').mockImplementation(async (_input, init) => {
        call += 1;
        seenHeaders.push({ ...((init?.headers as Record<string, string>) || {}) });
        if (call === 1) {
          streamA = controlledSseResponse();
          return streamA.response;
        }
        if (call === 2) {
          streamB = controlledSseResponse();
          return streamB.response;
        }
        streamC = controlledSseResponse();
        return streamC.response;
      });

      const received: string[] = [];
      const authResets = vi.fn();
      const manager = new SseStreamManager('/v1/projects/prj_01/runs/run_01/events', {
        baseReconnectDelayMs: 5,
        maxJitterMs: 0,
        onAuthReset: authResets,
      });
      manager.on('inv.event', (ev) => received.push(ev.id));

      manager.start();
      await vi.waitFor(() => expect(call).toBe(1));
      streamA.push(
        'id: ep1:run_01:1\nevent: inv.event\ndata: {"id":"ep1:run_01:1","eventId":"e1","eventType":"inv.run.created","runId":"run_01","sequence":1}\n\n',
      );
      await vi.waitFor(() => expect(received).toEqual(['ep1:run_01:1']));
      expect(manager.getLastEventId()).toBe('ep1:run_01:1');

      // Active in-place token replacement triggers teardown, clears cursor/dedup, and blocks stale chunks.
      setAuthToken(synthB);
      expect(authResets).toHaveBeenCalledTimes(1);
      expect(manager.getLastEventId()).toBeNull();
      streamA.push(
        'id: ep1:run_01:2\nevent: inv.event\ndata: {"id":"ep1:run_01:2","eventId":"e2","eventType":"inv.run.stale","runId":"run_01","sequence":2}\n\n',
      );
      streamA.close();
      await new Promise((r) => setTimeout(r, 20));
      expect(received).toEqual(['ep1:run_01:1']);

      // Restarting manager after replacement uses synthB cursorless and accepts ep1:run_01:1 again.
      manager.start();
      await vi.waitFor(() => expect(call).toBe(2));
      expect(seenHeaders[1].Authorization).toBe(`Bearer ${synthB}`);
      expect(seenHeaders[1]['Last-Event-ID']).toBeUndefined();
      streamB.push(
        'id: ep1:run_01:1\nevent: inv.event\ndata: {"id":"ep1:run_01:1","eventId":"e1","eventType":"inv.run.created","runId":"run_01","sequence":1}\n\n',
      );
      await vi.waitFor(() => expect(received).toEqual(['ep1:run_01:1', 'ep1:run_01:1']));
      expect(manager.getLastEventId()).toBe('ep1:run_01:1');

      // Replacement while manager is stopped still resets cursor/dedup via non-secret session epoch.
      manager.stop();
      streamB.close();
      setAuthToken(synthC);
      manager.start();
      await vi.waitFor(() => expect(call).toBe(3));
      expect(seenHeaders[2].Authorization).toBe(`Bearer ${synthC}`);
      expect(seenHeaders[2]['Last-Event-ID']).toBeUndefined();
      streamC.push(
        'id: ep1:run_01:1\nevent: inv.event\ndata: {"id":"ep1:run_01:1","eventId":"e1","eventType":"inv.run.created","runId":"run_01","sequence":1}\n\n',
      );
      await vi.waitFor(() => expect(received).toEqual(['ep1:run_01:1', 'ep1:run_01:1', 'ep1:run_01:1']));
      manager.stop();
      streamC.close();
    });
  });

  describe('Private credential-free auth session notification interface', () => {
    it('keeps listener registries private and emits only session presence and epoch across acquisition, replacement, and logout', () => {
      const synthAcquire = 'synthetic-cred-acquire-9a7f';
      const synthReplace = 'synthetic-cred-replace-4c2e';

      clearAuthToken();
      const initial = getAuthSessionState();
      expect(initial.authenticated).toBe(false);

      // No globally accessible mutable listener sets on globalThis.
      const globalRecord = globalThis as Record<string, unknown>;
      expect('__sv_auth_teardown_listeners' in globalRecord).toBe(false);
      expect('__sv_auth_token_change_listeners' in globalRecord).toBe(false);

      const events: Array<{ kind: 'teardown' | 'session'; args: unknown[]; observedDuringCallback: AuthSessionState }> = [];
      const unsubTeardown = onAuthTeardown((...args: unknown[]) => {
        events.push({ kind: 'teardown', args, observedDuringCallback: getAuthSessionState() });
      });
      const unsubSession = onAuthSessionChange((...args: unknown[]) => {
        events.push({ kind: 'session', args, observedDuringCallback: getAuthSessionState() });
      });

      // 1. Acquisition (unauthenticated -> synthAcquire)
      setAuthToken(synthAcquire);
      expect(events).toHaveLength(1);
      expect(events[0].kind).toBe('session');
      expect(events[0].args).toHaveLength(1);
      const acquireState = events[0].args[0] as AuthSessionState;
      expect(Object.keys(acquireState).sort()).toEqual(['authenticated', 'epoch']);
      expect(Object.isFrozen(acquireState)).toBe(true);
      expect(acquireState.authenticated).toBe(true);
      expect(acquireState.epoch).toBeGreaterThan(initial.epoch);

      // 2. Idempotent same-value call does not spuriously emit teardown or session notifications.
      setAuthToken(synthAcquire);
      expect(events).toHaveLength(1);

      // 3. Replacement (synthAcquire -> synthReplace) triggers teardown then session notification with incremented epoch.
      setAuthToken(synthReplace);
      expect(events).toHaveLength(3);
      expect(events[1].kind).toBe('teardown');
      expect(events[1].args).toEqual([]);
      expect(events[1].observedDuringCallback.authenticated).toBe(false);
      expect(events[1].observedDuringCallback.epoch).toBeGreaterThan(acquireState.epoch);

      expect(events[2].kind).toBe('session');
      expect(events[2].args).toHaveLength(1);
      const replaceState = events[2].args[0] as AuthSessionState;
      expect(Object.keys(replaceState).sort()).toEqual(['authenticated', 'epoch']);
      expect(Object.isFrozen(replaceState)).toBe(true);
      expect(replaceState.authenticated).toBe(true);
      expect(replaceState.epoch).toBeGreaterThan(events[1].observedDuringCallback.epoch);

      // 4. Logout via setAuthToken(null) and clearAuthToken() emits teardown then { authenticated: false, epoch }.
      setAuthToken(null);
      expect(events).toHaveLength(5);
      expect(events[3].kind).toBe('teardown');
      expect(events[3].args).toEqual([]);
      expect(events[4].kind).toBe('session');
      const logoutState = events[4].args[0] as AuthSessionState;
      expect(Object.keys(logoutState).sort()).toEqual(['authenticated', 'epoch']);
      expect(logoutState.authenticated).toBe(false);
      expect(logoutState.epoch).toBeGreaterThan(replaceState.epoch);

      // Verify zero credential leakage in any notification argument or globalThis key/value.
      const serializedNotifications = JSON.stringify(events);
      expect(serializedNotifications).not.toContain(synthAcquire);
      expect(serializedNotifications).not.toContain(synthReplace);
      expect(serializedNotifications).not.toContain('synthetic-cred');
      expect('__sv_auth_teardown_listeners' in globalRecord).toBe(false);
      expect('__sv_auth_token_change_listeners' in globalRecord).toBe(false);

      // Unsubscribe stops further delivery.
      unsubTeardown();
      unsubSession();
      const countBeforeUnsubCheck = events.length;
      setAuthToken(synthAcquire);
      clearAuthToken();
      expect(events).toHaveLength(countBeforeUnsubCheck);
    });
  });
});
