/**
 * SaintVision SSE Client
 * Implements:
 * - 1,000-entry eventId ring buffer deduplication (at-least-once bus)
 * - Exponential backoff with jitter (1s -> 2s -> 4s ... up to 30s)
 * - Last-Event-ID resume cursor
 * - In-memory Bearer authentication and auth-teardown abort
 * - Clean-EOF reconnect (handles server `: reconnect` stream rotation)
 * - Client latency measurement (run_event_delivery_lag_ms)
 */

import { getAuthToken, onAuthTeardown } from '@/shared/api/client';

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
  onError?: (error: SseStreamError) => void;
  onStateChange?: (state: SseConnectionState) => void;
  baseReconnectDelayMs?: number;
  maxJitterMs?: number;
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
  private readonly tokenProvider: () => string | null;
  private readonly onError?: (error: SseStreamError) => void;
  private readonly onStateChange?: (state: SseConnectionState) => void;
  private readonly baseReconnectDelayMs: number;
  private readonly maxJitterMs: number;

  constructor(url: string, options: SseStreamOptions = {}) {
    this.url = url;
    this.tokenProvider = options.getAuthToken ?? getAuthToken;
    this.onError = options.onError;
    this.onStateChange = options.onStateChange;
    this.baseReconnectDelayMs = options.baseReconnectDelayMs ?? 1000;
    this.maxJitterMs = options.maxJitterMs ?? 1000;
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
    this.isClosed = false;
    if (!this.unsubscribeAuthTeardown) {
      this.unsubscribeAuthTeardown = onAuthTeardown(() => {
        this.stop();
      });
    }
    this.onStateChange?.('connecting');
    void this.connect();
  }

  stop(): void {
    this.isClosed = true;
    if (this.reconnectTimer !== null) {
      clearTimeout(this.reconnectTimer);
      this.reconnectTimer = null;
    }
    if (this.abortController) {
      this.abortController.abort();
      this.abortController = null;
    }
    if (this.unsubscribeAuthTeardown) {
      this.unsubscribeAuthTeardown();
      this.unsubscribeAuthTeardown = null;
    }
    this.onStateChange?.('closed');
  }

  private async connect(): Promise<void> {
    if (this.isClosed) return;

    this.abortController = new AbortController();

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

    try {
      const response = await fetch(this.url, {
        headers,
        cache: 'no-store',
        signal: this.abortController.signal,
      });

      if (!response.ok) {
        const problem = await this.readProblem(response);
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

      // Successful connection: reset backoff
      this.retryAttempt = 0;
      this.onStateChange?.('connected');

      const reader = response.body?.getReader();
      if (!reader) throw new Error('Response body has no readable stream.');

      const decoder = new TextDecoder();
      let buffer = '';

      while (!this.isClosed) {
        const { done, value } = await reader.read();
        if (done) {
          buffer += decoder.decode();
          break;
        }

        buffer += decoder.decode(value, { stream: true });
        buffer = this.drainBuffer(buffer);
      }

      if (buffer.trim()) {
        this.parseBlock(buffer);
      }

      // Clean EOF (e.g. server 25s `: reconnect` rotation or upstream disconnect) must resume via Last-Event-ID.
      if (!this.isClosed) {
        this.scheduleReconnect();
      }
    } catch {
      if (this.isClosed) return;
      this.scheduleReconnect();
    }
  }

  private drainBuffer(raw: string): string {
    const normalized = raw.replace(/\r\n/g, '\n');
    const blocks = normalized.split('\n\n');
    const remainder = blocks.pop() || '';
    for (const block of blocks) {
      if (block.trim()) {
        this.parseBlock(block);
      }
    }
    return remainder;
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

  private parseBlock(block: string): void {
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
    if (!dataStr) return;

    // Deduplication via 1,000-entry ring buffer
    if (id) {
      if (this.ringBuffer.has(id)) {
        return; // drop duplicate
      }
      this.ringBuffer.add(id);
      this.lastEventId = id;
    }

    try {
      const parsedData = JSON.parse(dataStr);

      // Latency Measurement (SLO P95 <= 5s)
      if (parsedData?.occurredAt) {
        const sentTime = new Date(parsedData.occurredAt).getTime();
        const now = Date.now();
        const lagMs = Math.max(0, now - sentTime);
        // Telemetry hook
        if (typeof window !== 'undefined' && (window as unknown as { __saintvision_sse_lag_ms?: number }).__saintvision_sse_lag_ms !== undefined) {
          (window as unknown as { __saintvision_sse_lag_ms: number }).__saintvision_sse_lag_ms = lagMs;
        }
      }

      const sseEvent: SseEvent = {
        id,
        event,
        data: parsedData,
        occurredAt: parsedData?.occurredAt,
      };

      const listeners = this.handlers.get(event);
      if (listeners) {
        listeners.forEach((handler) => handler(sseEvent));
      }

      // Also notify wildcards if any
      const wildcards = this.handlers.get('*');
      if (wildcards) {
        wildcards.forEach((handler) => handler(sseEvent));
      }
    } catch {
      // Ignored malformed event data
    }
  }

  private scheduleReconnect(): void {
    if (this.isClosed) return;
    this.retryAttempt++;
    this.onStateChange?.('reconnecting');
    // Exponential backoff with jitter: min(base * 2^(attempt-1), 30000) + random(0, maxJitter)
    const baseDelay = Math.min(this.baseReconnectDelayMs * Math.pow(2, this.retryAttempt - 1), 30000);
    const jitter = this.maxJitterMs > 0 ? Math.random() * this.maxJitterMs : 0;
    const delay = baseDelay + jitter;

    this.reconnectTimer = setTimeout(() => {
      this.reconnectTimer = null;
      if (!this.isClosed) {
        void this.connect();
      }
    }, delay);
  }
}
