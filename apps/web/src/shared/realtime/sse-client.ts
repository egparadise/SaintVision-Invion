/**
 * SaintVision SSE Client
 * Implements:
 * - 1,000-entry eventId ring buffer deduplication (at-least-once bus)
 * - Bounded exponential backoff with jitter across transport errors and premature EOFs
 * - Last-Event-ID resume cursor committed only after complete, parseable event acceptance
 * - In-memory Bearer authentication and full session-state reset on auth teardown
 * - Clean-EOF reconnect (handles server `: reconnect` stream rotation)
 * - Client latency measurement (run_event_delivery_lag_ms)
 */

import { getAuthSessionState, getAuthToken, onAuthTeardown } from '@/shared/api/client';

export interface SseEvent<T = unknown> {
  id: string;
  event: string;
  data: T;
  occurredAt?: string;
}

export type SseEventHandler<T = unknown> = (event: SseEvent<T>) => void;

export type SseConnectionState = 'connecting' | 'connected' | 'reconnecting' | 'closed' | 'error';

export interface SseStreamError {
  status?: number;
  code?: string;
  message: string;
  retryable: boolean;
}

export interface SseStreamOptions {
  getAuthToken?: () => string | null;
  acceptEvent?: (event: SseEvent) => boolean;
  onError?: (error: SseStreamError) => void;
  onStateChange?: (state: SseConnectionState) => void;
  onAuthReset?: () => void;
  baseReconnectDelayMs?: number;
  maxReconnectDelayMs?: number;
  maxJitterMs?: number;
  healthyStreamDurationMs?: number;
}

export class RingBuffer<T> {
  private buffer: T[] = [];
  private set = new Set<T>();
  private maxSize: number;

  constructor(maxSize: number = 1000) {
    this.maxSize = maxSize;
  }

  has(item: T): boolean {
    return this.set.has(item);
  }

  add(item: T): void {
    if (this.set.has(item)) return;

    if (this.buffer.length >= this.maxSize) {
      const removed = this.buffer.shift();
      if (removed !== undefined) {
        this.set.delete(removed);
      }
    }

    this.buffer.push(item);
    this.set.add(item);
  }

  clear(): void {
    this.buffer = [];
    this.set.clear();
  }
}

export class SseStreamManager {
  private url: string;
  private lastEventId: string | null = null;
  private ringBuffer = new RingBuffer<string>(1000);
  private handlers = new Map<string, Set<SseEventHandler>>();
  private abortController: AbortController | null = null;
  private reconnectTimer: ReturnType<typeof setTimeout> | null = null;
  private unsubscribeAuthTeardown: (() => void) | null = null;
  private retryAttempt = 0;
  private isClosed = false;
  private sessionGeneration = 0;
  private sessionEpoch: number | null = null;
  private readonly tokenProvider: () => string | null;
  private readonly acceptEvent?: (event: SseEvent) => boolean;
  private readonly onError?: (error: SseStreamError) => void;
  private readonly onStateChange?: (state: SseConnectionState) => void;
  private readonly onAuthReset?: () => void;
  private readonly baseReconnectDelayMs: number;
  private readonly maxReconnectDelayMs: number;
  private readonly maxJitterMs: number;
  private readonly healthyStreamDurationMs: number;

  constructor(url: string, options: SseStreamOptions = {}) {
    this.url = url;
    this.tokenProvider = options.getAuthToken ?? getAuthToken;
    this.acceptEvent = options.acceptEvent;
    this.onError = options.onError;
    this.onStateChange = options.onStateChange;
    this.onAuthReset = options.onAuthReset;
    this.baseReconnectDelayMs = options.baseReconnectDelayMs ?? 1000;
    this.maxReconnectDelayMs = options.maxReconnectDelayMs ?? 30000;
    this.maxJitterMs = options.maxJitterMs ?? 1000;
    this.healthyStreamDurationMs = options.healthyStreamDurationMs ?? 10000;
  }

  getLastEventId(): string | null {
    return this.lastEventId;
  }

  on<T>(eventType: string, handler: SseEventHandler<T>): () => void {
    if (!this.handlers.has(eventType)) {
      this.handlers.set(eventType, new Set());
    }
    const set = this.handlers.get(eventType)!;
    set.add(handler as SseEventHandler);

    return () => {
      set.delete(handler as SseEventHandler);
      if (set.size === 0) {
        this.handlers.delete(eventType);
      }
    };
  }

  start(): void {
    this.clearPendingConnection();
    const currentEpoch = getAuthSessionState().epoch;
    if (this.sessionEpoch !== null && currentEpoch !== this.sessionEpoch) {
      this.lastEventId = null;
      this.ringBuffer.clear();
      this.retryAttempt = 0;
    }
    this.sessionEpoch = currentEpoch;
    this.isClosed = false;
    const generation = ++this.sessionGeneration;
    if (!this.unsubscribeAuthTeardown) {
      this.unsubscribeAuthTeardown = onAuthTeardown(() => {
        this.handleAuthTeardown();
      });
    }
    this.onStateChange?.('connecting');
    void this.connect(generation);
  }

  stop(): void {
    this.isClosed = true;
    this.sessionGeneration++;
    this.clearPendingConnection();
    if (this.unsubscribeAuthTeardown) {
      this.unsubscribeAuthTeardown();
      this.unsubscribeAuthTeardown = null;
    }
    this.onStateChange?.('closed');
  }

  private clearPendingConnection(): void {
    if (this.reconnectTimer !== null) {
      clearTimeout(this.reconnectTimer);
      this.reconnectTimer = null;
    }
    if (this.abortController) {
      this.abortController.abort();
      this.abortController = null;
    }
  }

  private handleAuthTeardown(): void {
    this.isClosed = true;
    this.sessionGeneration++;
    this.clearPendingConnection();
    if (this.unsubscribeAuthTeardown) {
      this.unsubscribeAuthTeardown();
      this.unsubscribeAuthTeardown = null;
    }
    // Clear all session-owned replay cursor, dedup, and backoff state.
    this.sessionEpoch = null;
    this.lastEventId = null;
    this.ringBuffer.clear();
    this.retryAttempt = 0;
    this.onAuthReset?.();
    this.onStateChange?.('closed');
  }

  private isStale(generation: number): boolean {
    return this.isClosed || generation !== this.sessionGeneration;
  }

  private async connect(generation: number): Promise<void> {
    if (this.isStale(generation)) return;

    const controller = new AbortController();
    this.abortController = controller;

    const headers: Record<string, string> = {
      Accept: 'text/event-stream',
    };
    const token = this.tokenProvider();
    if (token) {
      headers.Authorization = `Bearer ${token}`;
    }
    if (this.lastEventId) {
      headers['Last-Event-ID'] = this.lastEventId;
    }

    let acceptedEventsInStream = 0;

    try {
      const response = await fetch(this.url, {
        headers,
        cache: 'no-store',
        signal: controller.signal,
      });

      if (this.isStale(generation)) return;

      if (!response.ok) {
        const problem = await this.readProblem(response);
        if (this.isStale(generation)) return;
        const nonRetryable = response.status >= 400 && response.status < 500 && response.status !== 408 && response.status !== 429;
        const streamError: SseStreamError = {
          status: response.status,
          code: problem?.code,
          message: problem?.detail || `SSE HTTP ${response.status}: ${response.statusText}`,
          retryable: !nonRetryable,
        };
        this.onError?.(streamError);
        if (nonRetryable) {
          this.onStateChange?.('error');
          return;
        }
        throw new Error(streamError.message);
      }

      const connectedAt = Date.now();
      this.onStateChange?.('connected');

      const reader = response.body?.getReader();
      if (!reader) throw new Error('Response body has no readable stream.');

      const decoder = new TextDecoder();
      let buffer = '';

      while (!this.isStale(generation)) {
        const { done, value } = await reader.read();
        if (this.isStale(generation)) {
          try {
            await reader.cancel();
          } catch {
            // ignore cancel error after teardown
          }
          return;
        }
        if (done) {
          buffer += decoder.decode();
          const drained = this.drainBuffer(buffer, generation);
          acceptedEventsInStream += drained.accepted;
          // Discard any unterminated trailing frame (missing blank-line delimiter before EOF).
          break;
        }

        buffer += decoder.decode(value, { stream: true });
        const drained = this.drainBuffer(buffer, generation);
        buffer = drained.remainder;
        acceptedEventsInStream += drained.accepted;
      }

      if (this.isStale(generation)) return;

      // Reset backoff only after meaningful stream progress or a healthy stream duration;
      // repeated immediate/premature HTTP 200 EOFs keep increasing backoff.
      const streamDurationMs = Date.now() - connectedAt;
      if (acceptedEventsInStream > 0 || streamDurationMs >= this.healthyStreamDurationMs) {
        this.retryAttempt = 0;
      }
      this.scheduleReconnect(generation);
    } catch {
      if (this.isStale(generation)) return;
      this.scheduleReconnect(generation);
    }
  }

  private drainBuffer(raw: string, generation: number): { remainder: string; accepted: number } {
    const normalized = raw.replace(/\r\n/g, '\n');
    const blocks = normalized.split('\n\n');
    const remainder = blocks.pop() || '';
    let accepted = 0;
    for (const block of blocks) {
      if (this.isStale(generation)) break;
      if (block.trim() && this.parseBlock(block, generation)) {
        accepted++;
      }
    }
    return { remainder, accepted };
  }

  private async readProblem(response: Response): Promise<{ code?: string; detail?: string } | null> {
    try {
      const contentType = response.headers.get('content-type') || '';
      if (!contentType.includes('json')) return null;
      const body = (await response.json()) as Record<string, unknown>;
      return {
        code: typeof body.code === 'string' ? body.code : undefined,
        detail: typeof body.detail === 'string' ? body.detail : undefined,
      };
    } catch {
      return null;
    }
  }

  private parseBlock(block: string, generation?: number): boolean {
    if (generation !== undefined && this.isStale(generation)) {
      return false;
    }

    let id = '';
    let event = 'message';
    const dataLines: string[] = [];

    for (const rawLine of block.replace(/\r\n/g, '\n').split('\n')) {
      if (!rawLine || rawLine.startsWith(':')) {
        continue;
      }
      if (rawLine.startsWith('id:')) {
        id = rawLine.slice(3).trim();
      } else if (rawLine.startsWith('event:')) {
        event = rawLine.slice(6).trim();
      } else if (rawLine.startsWith('data:')) {
        dataLines.push(rawLine.slice(5).trim());
      }
    }

    const dataStr = dataLines.join('\n');
    if (!dataStr) return false;

    // Deduplication via 1,000-entry ring buffer
    if (id) {
      if (this.ringBuffer.has(id)) {
        return false; // drop duplicate
      }
    }

    let parsedData: unknown;
    try {
      parsedData = JSON.parse(dataStr);
    } catch {
      // Malformed or truncated JSON: never commit replay cursor or dedup state.
      return false;
    }

    const occurredAt =
      parsedData &&
      typeof parsedData === 'object' &&
      'occurredAt' in parsedData &&
      typeof (parsedData as { occurredAt?: unknown }).occurredAt === 'string'
        ? (parsedData as { occurredAt: string }).occurredAt
        : undefined;

    const sseEvent: SseEvent = {
      id,
      event,
      data: parsedData,
      ...(occurredAt !== undefined ? { occurredAt } : {}),
    };

    if (this.acceptEvent && !this.acceptEvent(sseEvent)) {
      // Unaccepted payload: never commit replay cursor or dedup state.
      return false;
    }

    // Commit dedup and replay cursor only after complete, parseable, accepted event.
    if (id) {
      this.ringBuffer.add(id);
      this.lastEventId = id;
    }

    // Meaningful progress achieved: reset backoff streak.
    this.retryAttempt = 0;

    // Latency Measurement (SLO P95 <= 5s)
    if (occurredAt) {
      const sentTime = new Date(occurredAt).getTime();
      const now = Date.now();
      const lagMs = Math.max(0, now - sentTime);
      // Telemetry hook
      if (
        typeof window !== 'undefined' &&
        (window as unknown as { __saintvision_sse_lag_ms?: number }).__saintvision_sse_lag_ms !== undefined
      ) {
        (window as unknown as { __saintvision_sse_lag_ms: number }).__saintvision_sse_lag_ms = lagMs;
      }
    }

    const listeners = this.handlers.get(event);
    if (listeners) {
      for (const handler of Array.from(listeners)) {
        if (generation !== undefined && this.isStale(generation)) return true;
        handler(sseEvent);
      }
    }

    // Also notify wildcards if any
    const wildcards = this.handlers.get('*');
    if (wildcards) {
      for (const handler of Array.from(wildcards)) {
        if (generation !== undefined && this.isStale(generation)) return true;
        handler(sseEvent);
      }
    }

    return true;
  }

  private scheduleReconnect(generation: number): void {
    if (this.isStale(generation)) return;
    if (this.reconnectTimer !== null) {
      clearTimeout(this.reconnectTimer);
      this.reconnectTimer = null;
    }
    this.retryAttempt++;
    this.onStateChange?.('reconnecting');
    // Bounded exponential backoff with jitter: min(base * 2^(attempt-1), max) + random(0, maxJitter)
    const baseDelay = Math.min(
      this.baseReconnectDelayMs * Math.pow(2, this.retryAttempt - 1),
      this.maxReconnectDelayMs,
    );
    const jitter = this.maxJitterMs > 0 ? Math.random() * this.maxJitterMs : 0;
    const delay = baseDelay + jitter;

    this.reconnectTimer = setTimeout(() => {
      this.reconnectTimer = null;
      if (!this.isStale(generation)) {
        void this.connect(generation);
      }
    }, delay);
  }
}
