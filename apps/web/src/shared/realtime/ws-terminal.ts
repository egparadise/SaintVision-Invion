/**
 * SaintVision Web Terminal Client
 * WebSocket client for PTY terminal interaction.
 * Uses 30s one-time tickets with subprotocol 'inv-terminal-v1',
 * handles canonical TerminalBrowserOutput / TerminalFrameInput frames,
 * surfaces close-code diagnostics (4403 auth/expiry, 4429 slot limit, 1011 internal),
 * and maintains backward compatibility with legacy frame mocks.
 */

export interface TerminalMessage {
  type: 'data' | 'resize' | 'ping' | 'pong';
  payload?: string;
  cols?: number;
  rows?: number;
  sequence?: number;
}

export interface TerminalBrowserOutputFrame {
  sessionId: string;
  sequence: number;
  cursor: number;
  text: string;
  outputMode: 'redacted-complete-lines';
}

export interface TerminalFrameInput {
  sequence: number;
  cursor: number;
  operation: 'poll' | 'input' | 'resize';
  dataBase64: string;
  rows: number;
  columns: number;
  nonce: string;
}

export type TerminalCloseCategory =
  | 'normal'
  | 'auth_or_expired'
  | 'slot_limit'
  | 'server_error'
  | 'network_drop';

export interface TerminalCloseDetail {
  code: number;
  reason: string;
  wasClean: boolean;
  category: TerminalCloseCategory;
}

export interface WsTerminalClientOptions {
  protocolMode?: 'legacy' | 'canonical';
  expectedSessionId?: string;
  rows?: number;
  columns?: number;
  onBrowserOutput?: (frame: TerminalBrowserOutputFrame) => void;
  onCloseDetail?: (detail: TerminalCloseDetail) => void;
}

export type TerminalDataHandler = (data: string) => void;
export type TerminalStatusHandler = (status: 'connecting' | 'connected' | 'disconnected' | 'error') => void;

function generateHexNonce64(): string {
  const bytes = new Uint8Array(32);
  if (typeof globalThis.crypto?.getRandomValues === 'function') {
    globalThis.crypto.getRandomValues(bytes);
  } else {
    for (let i = 0; i < bytes.length; i += 1) {
      bytes[i] = (i * 17 + 13) & 0xff;
    }
  }
  return Array.from(bytes)
    .map((b) => b.toString(16).padStart(2, '0'))
    .join('');
}

function encodeUtf8Base64(text: string): string {
  const bytes = new TextEncoder().encode(text);
  let binary = '';
  for (let i = 0; i < bytes.length; i += 1) {
    binary += String.fromCharCode(bytes[i]);
  }
  return btoa(binary);
}

function isTerminalBrowserOutputFrame(value: unknown): value is TerminalBrowserOutputFrame {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return false;
  const r = value as Record<string, unknown>;
  return (
    typeof r.sessionId === 'string' &&
    r.sessionId.length > 0 &&
    typeof r.sequence === 'number' &&
    Number.isInteger(r.sequence) &&
    r.sequence >= 0 &&
    typeof r.cursor === 'number' &&
    Number.isInteger(r.cursor) &&
    r.cursor >= 0 &&
    typeof r.text === 'string' &&
    r.outputMode === 'redacted-complete-lines'
  );
}

export function classifyTerminalCloseCode(code: number): TerminalCloseCategory {
  if (code === 4403) return 'auth_or_expired';
  if (code === 4429) return 'slot_limit';
  if (code === 1011) return 'server_error';
  if (code === 1000) return 'normal';
  return 'network_drop';
}

export class WsTerminalClient {
  private wsUrl: string;
  private ws: WebSocket | null = null;
  private onData: TerminalDataHandler;
  private onStatus: TerminalStatusHandler;
  private options: WsTerminalClientOptions;
  private isClosed = false;
  private hasConfirmedSession = false;
  private sequenceCounter = 0;
  private acknowledgedCursor = 0;
  private rows: number;
  private columns: number;

  constructor(
    wsUrl: string,
    onData: TerminalDataHandler,
    onStatus: TerminalStatusHandler,
    options: WsTerminalClientOptions = {}
  ) {
    this.wsUrl = wsUrl;
    this.onData = onData;
    this.onStatus = onStatus;
    this.options = options;
    this.rows = options.rows ?? 24;
    this.columns = options.columns ?? 80;
  }

  connect(oneTimeTicket: string): void {
    this.isClosed = false;
    this.hasConfirmedSession = false;
    this.acknowledgedCursor = 0;
    this.sequenceCounter = 0;
    this.onStatus('connecting');

    // Canonical WebSocket: no query string, strict 'inv-terminal-v1' subprotocol
    this.ws = new WebSocket(this.wsUrl, ['inv-terminal-v1']);

    this.ws.onopen = () => {
      // First frame MUST be { ticket } authentication frame
      try {
        this.ws?.send(JSON.stringify({ ticket: oneTimeTicket }));
      } catch {
        this.onStatus('error');
        return;
      }
      // Canonical inv-terminal-v1 stays 'connecting' until server confirms
      // ticket redemption with an initial TerminalBrowserOutput for sessionId.
      if (this.options.protocolMode !== 'canonical') {
        this.hasConfirmedSession = true;
        this.onStatus('connected');
      }
    };

    this.ws.onmessage = (event) => {
      if (typeof event.data !== 'string') return;
      try {
        const parsed: unknown = JSON.parse(event.data);
        if (isTerminalBrowserOutputFrame(parsed)) {
          if (this.options.protocolMode === 'canonical') {
            if (
              this.options.expectedSessionId &&
              parsed.sessionId !== this.options.expectedSessionId
            ) {
              return;
            }
            if (!this.hasConfirmedSession) {
              this.hasConfirmedSession = true;
              this.onStatus('connected');
            }
          }
          this.acknowledgedCursor = parsed.cursor;
          this.options.onBrowserOutput?.(parsed);
          if (parsed.text.length > 0) {
            this.onData(parsed.text);
          }
          return;
        }
        if (this.options.protocolMode === 'canonical') {
          return;
        }
        const msg = parsed as TerminalMessage;
        if (msg && msg.type === 'data' && typeof msg.payload === 'string') {
          this.onData(msg.payload);
        }
      } catch {
        if (this.options.protocolMode === 'canonical') {
          return;
        }
        // Fallback for raw text frame (legacy mode only)
        this.onData(event.data);
      }
    };

    this.ws.onerror = () => {
      this.onStatus('error');
    };

    this.ws.onclose = (event?: CloseEvent) => {
      this.hasConfirmedSession = false;
      if (!this.isClosed) {
        const code = typeof event?.code === 'number' ? event.code : 1000;
        const reason = typeof event?.reason === 'string' ? event.reason : '';
        const wasClean = Boolean(event?.wasClean);
        const category = classifyTerminalCloseCode(code);
        this.options.onCloseDetail?.({ code, reason, wasClean, category });
        if (category === 'auth_or_expired' || category === 'slot_limit' || category === 'server_error') {
          this.onStatus('error');
        } else {
          this.onStatus('disconnected');
        }
      }
    };
  }

  sendInput(data: string): void {
    if (this.options.protocolMode === 'canonical' && !this.hasConfirmedSession) {
      return;
    }
    if (this.ws && this.ws.readyState === WebSocket.OPEN) {
      this.sequenceCounter++;
      if (this.options.protocolMode === 'canonical') {
        const frame: TerminalFrameInput = {
          sequence: this.sequenceCounter,
          cursor: this.acknowledgedCursor,
          operation: 'input',
          dataBase64: encodeUtf8Base64(data),
          rows: this.rows,
          columns: this.columns,
          nonce: generateHexNonce64(),
        };
        this.ws.send(JSON.stringify(frame));
        return;
      }
      const msg: TerminalMessage = {
        type: 'data',
        payload: data,
        sequence: this.sequenceCounter,
      };
      this.ws.send(JSON.stringify(msg));
    }
  }

  getSequence(): number {
    return this.sequenceCounter;
  }

  getAcknowledgedCursor(): number {
    return this.acknowledgedCursor;
  }

  isSessionConfirmed(): boolean {
    return this.hasConfirmedSession;
  }

  sendResize(cols: number, rows: number): void {
    this.columns = Math.max(1, Math.min(400, Math.round(cols)));
    this.rows = Math.max(1, Math.min(200, Math.round(rows)));
    if (this.options.protocolMode === 'canonical' && !this.hasConfirmedSession) {
      return;
    }
    if (this.ws && this.ws.readyState === WebSocket.OPEN) {
      if (this.options.protocolMode === 'canonical') {
        this.sequenceCounter++;
        const frame: TerminalFrameInput = {
          sequence: this.sequenceCounter,
          cursor: this.acknowledgedCursor,
          operation: 'resize',
          dataBase64: '',
          rows: this.rows,
          columns: this.columns,
          nonce: generateHexNonce64(),
        };
        this.ws.send(JSON.stringify(frame));
        return;
      }
      const msg: TerminalMessage = {
        type: 'resize',
        cols,
        rows,
      };
      this.ws.send(JSON.stringify(msg));
    }
  }

  disconnect(): void {
    this.isClosed = true;
    this.hasConfirmedSession = false;
    if (this.ws) {
      this.ws.close();
      this.ws = null;
    }
    this.onStatus('disconnected');
  }
}
