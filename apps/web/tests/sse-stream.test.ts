import { describe, it, expect, vi, afterEach } from 'vitest';
import { RingBuffer, SseStreamManager } from '../src/shared/realtime/sse-client';
import { parseRunTimelineEvent } from '../src/features/runs/RunTimelineStreamPanel';
import { clearAuthToken, setAuthToken } from '../src/shared/api/client';

function sseResponse(chunks: string[], status = 200, headers: Record<string, string> = { 'Content-Type': 'text/event-stream' }): Response {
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

describe('S01-FE: SSE Real-Time Stream Manager & Deduplication', () => {
  afterEach(() => {
    clearAuthToken();
    vi.restoreAllMocks();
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
      (manager as unknown as { parseBlock: (b: string) => void }).parseBlock(block);

      expect(handler).toHaveBeenCalledTimes(1);
      expect(handler).toHaveBeenCalledWith({
        id: 'evt_101',
        event: 'heartbeat',
        data: { activeNodes: 5 },
      });

      // Unsubscribe
      unsubscribe();

      const nextBlock = 'id: evt_102\nevent: heartbeat\ndata: {"activeNodes": 5}\n';
      (manager as unknown as { parseBlock: (b: string) => void }).parseBlock(nextBlock);

      // Handler should not be called again after unsubscribe
      expect(handler).toHaveBeenCalledTimes(1);
    });

    it('drops duplicate event IDs using the ring buffer', () => {
      const manager = new SseStreamManager('/v1/projects/prj_01JABCDE/runs/run_01JSHARD_01/events');
      const handler = vi.fn();

      manager.on('status_update', handler);

      const block1 = 'id: evt_unique_1\nevent: status_update\ndata: {"status": "running"}\n';
      (manager as unknown as { parseBlock: (b: string) => void }).parseBlock(block1);
      expect(handler).toHaveBeenCalledTimes(1);

      // Duplicate delivery with same event ID
      (manager as unknown as { parseBlock: (b: string) => void }).parseBlock(block1);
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
  });
});
