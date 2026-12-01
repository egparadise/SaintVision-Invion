import Ajv2020, { type ValidateFunction } from 'ajv/dist/2020.js';
import addFormats from 'ajv-formats';
import coreSchema from '../../../../../contracts/v1alpha1/core.schema.json';
import type {
  TerminalBrowserOutput as CanonicalTerminalBrowserOutput,
  TerminalTicketAuthFrame as CanonicalTerminalTicketAuthFrame,
  TerminalTicketInput as CanonicalTerminalTicketInput,
  TerminalTicketResult as CanonicalTerminalTicketResult,
} from '../../../../../packages/contracts-ts/src';
import { ApiError, apiClient, isProblemDetails } from './client';
import type { ProblemDetails } from '@/contracts/types';

export type TerminalBrowserOutput = CanonicalTerminalBrowserOutput;
export type TerminalTicketInput = CanonicalTerminalTicketInput;
export type TerminalTicketResult = CanonicalTerminalTicketResult;
export type TerminalTicketAuthFrame = CanonicalTerminalTicketAuthFrame;

const TICKET_PATTERN = /^[0-9a-f]{64}$/;
const UUID_PATTERN = /^[0-9a-f]{8}-[0-9a-f]{4}-[1-8][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i;
const REDACT_64_HEX = /\b[0-9a-f]{64}\b/gi;
const TERMINAL_BROWSER_OUTPUT_KEYS = ['cursor', 'outputMode', 'sequence', 'sessionId', 'text'].join(',');
const MAX_TERMINAL_OUTPUT_SEQUENCE = 4096;
const MAX_TERMINAL_OUTPUT_CURSOR = 65536;
const MAX_TERMINAL_OUTPUT_TEXT_LENGTH = 131072;

let compiledTerminalBrowserOutputValidator: ValidateFunction<CanonicalTerminalBrowserOutput> | null = null;
try {
  const ajv = new Ajv2020({ strict: false });
  addFormats(ajv);
  ajv.addSchema(coreSchema);
  compiledTerminalBrowserOutputValidator = ajv.compile<CanonicalTerminalBrowserOutput>({
    $ref: `${coreSchema.$id}#/$defs/TerminalBrowserOutput`,
  });
} catch {
  compiledTerminalBrowserOutputValidator = null;
}

function unicodeCodePointLength(text: string): number {
  if (text.length <= MAX_TERMINAL_OUTPUT_TEXT_LENGTH) return text.length;
  let count = 0;
  for (let i = 0; i < text.length; i += 1) {
    const code = text.charCodeAt(i);
    if (code >= 0xd800 && code <= 0xdbff && i + 1 < text.length) {
      const next = text.charCodeAt(i + 1);
      if (next >= 0xdc00 && next <= 0xdfff) {
        i += 1;
      }
    }
    count += 1;
    if (count > MAX_TERMINAL_OUTPUT_TEXT_LENGTH) return count;
  }
  return count;
}

function isStructurallyValidTerminalBrowserOutput(
  value: unknown,
): value is CanonicalTerminalBrowserOutput {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return false;
  const r = value as Record<string, unknown>;
  if (Object.keys(r).sort().join(',') !== TERMINAL_BROWSER_OUTPUT_KEYS) return false;
  return (
    typeof r.sessionId === 'string' &&
    UUID_PATTERN.test(r.sessionId) &&
    typeof r.sequence === 'number' &&
    Number.isInteger(r.sequence) &&
    r.sequence >= 0 &&
    r.sequence <= MAX_TERMINAL_OUTPUT_SEQUENCE &&
    typeof r.cursor === 'number' &&
    Number.isInteger(r.cursor) &&
    r.cursor >= 0 &&
    r.cursor <= MAX_TERMINAL_OUTPUT_CURSOR &&
    typeof r.text === 'string' &&
    unicodeCodePointLength(r.text) <= MAX_TERMINAL_OUTPUT_TEXT_LENGTH &&
    r.outputMode === 'redacted-complete-lines'
  );
}

/**
 * Runtime-validate a canonical TerminalBrowserOutput frame against
 * contracts/v1alpha1/core.schema.json#/$defs/TerminalBrowserOutput
 * and optionally verify it binds to expectedSessionId.
 */
export function isValidTerminalBrowserOutput(
  value: unknown,
  expectedSessionId?: string,
): value is CanonicalTerminalBrowserOutput {
  const schemaValid = compiledTerminalBrowserOutputValidator
    ? Boolean(compiledTerminalBrowserOutputValidator(value))
    : isStructurallyValidTerminalBrowserOutput(value);
  if (!schemaValid) return false;
  const frame = value as CanonicalTerminalBrowserOutput;
  if (expectedSessionId !== undefined) {
    if (!UUID_PATTERN.test(expectedSessionId) || frame.sessionId !== expectedSessionId) {
      return false;
    }
  }
  return true;
}

export type TerminalProblemCategory =
  | 'auth_expired'
  | 'permission_denied'
  | 'workspace_mismatch'
  | 'already_attached'
  | 'lease_expired'
  | 'contract_invalid'
  | 'service_unavailable'
  | 'unknown';

export interface ClassifiedTerminalProblem {
  code: string | null;
  status: number | null;
  category: TerminalProblemCategory;
  message: string;
  retryable: boolean;
}

export function isCanonicalCommandUuid(value?: string | null): boolean {
  if (!value || typeof value !== 'string') return false;
  return UUID_PATTERN.test(value.trim());
}

function sanitizeMessage(raw: string): string {
  return raw.replace(REDACT_64_HEX, '[redacted-credential]');
}

function extractProblem(err: unknown): ProblemDetails | null {
  if (err instanceof ApiError && err.problem) return err.problem;
  if (isProblemDetails(err)) return err;
  if (err && typeof err === 'object' && 'problem' in err) {
    const candidate = (err as { problem?: unknown }).problem;
    if (isProblemDetails(candidate)) return candidate;
  }
  return null;
}

export function classifyTerminalProblem(err: unknown): ClassifiedTerminalProblem {
  const problem = extractProblem(err);
  if (problem) {
    const code = problem.code || null;
    const status = problem.status;
    const detail = sanitizeMessage(problem.detail || problem.title || 'PTY 티켓 요청 거부');
    if (code === 'AUTH-0070') {
      return {
        code,
        status,
        category: 'auth_expired',
        message: `[AUTH-0070 권한 없음 / 실행 만료]: ${detail}`,
        retryable: false,
      };
    }
    if (code === 'AUTH-0030') {
      return {
        code,
        status,
        category: 'permission_denied',
        message: `[AUTH-0030 프로젝트 권한 거부]: ${detail}`,
        retryable: false,
      };
    }
    if (code === 'AUTH-0011') {
      return {
        code,
        status,
        category: 'workspace_mismatch',
        message: `[AUTH-0011 워크스페이스 불일치]: ${detail}`,
        retryable: false,
      };
    }
    if (code === 'RES-0007' || status === 409) {
      return {
        code: code || 'RES-0007',
        status,
        category: 'already_attached',
        message: `[${code || 'RES-0007'} 활성 터미널 중복 연결]: ${detail}`,
        retryable: true,
      };
    }
    if (code === 'LEASE-0003') {
      return {
        code,
        status,
        category: 'lease_expired',
        message: `[LEASE-0003 리소스 리스 만료]: ${detail}`,
        retryable: false,
      };
    }
    if (code === 'VAL-0002' || code === 'VAL-0003' || status === 422) {
      return {
        code: code || 'VAL-0002',
        status,
        category: 'contract_invalid',
        message: `[${code || 'VAL-0002'} 계약 검증 실패]: ${detail}`,
        retryable: false,
      };
    }
    if (status >= 500) {
      return {
        code,
        status,
        category: 'service_unavailable',
        message: `[${status}${code ? ` ${code}` : ''} 서비스 일시 불가]: ${detail}`,
        retryable: true,
      };
    }
    return {
      code,
      status,
      category: 'unknown',
      message: `[${status}${code ? ` ${code}` : ''}]: ${detail}`,
      retryable: Boolean(problem.retryable),
    };
  }

  const rawMsg = sanitizeMessage(err instanceof Error ? err.message : String(err));
  if (rawMsg.includes('AUTH-0070')) {
    return { code: 'AUTH-0070', status: 403, category: 'auth_expired', message: rawMsg, retryable: false };
  }
  if (rawMsg.includes('AUTH-0030')) {
    return { code: 'AUTH-0030', status: 403, category: 'permission_denied', message: rawMsg, retryable: false };
  }
  if (rawMsg.includes('RES-0007') || rawMsg.includes('409')) {
    return { code: 'RES-0007', status: 409, category: 'already_attached', message: rawMsg, retryable: true };
  }
  if (rawMsg.includes('VAL-0002')) {
    return { code: 'VAL-0002', status: 422, category: 'contract_invalid', message: rawMsg, retryable: false };
  }
  return { code: null, status: null, category: 'unknown', message: rawMsg, retryable: true };
}

/**
 * Runtime-check the canonical single-use PTY ticket response before consumers
 * pass it to the WebSocket transport. Values are deliberately omitted from
 * errors because `ticket` is a bearer credential.
 */
export function parseTerminalTicketResult(
  value: unknown,
  workspaceId: string,
): TerminalTicketResult {
  if (!value || typeof value !== 'object' || Array.isArray(value)) {
    throw new Error('TerminalTicketResult response must be an object');
  }

  const body = value as Record<string, unknown>;
  const expectedKeys = ['expiresAt', 'sessionId', 'ticket', 'websocketPath'];
  if (
    Object.keys(body).sort().join(',') !== expectedKeys.join(',') ||
    typeof body.ticket !== 'string' || !TICKET_PATTERN.test(body.ticket) ||
    typeof body.expiresAt !== 'string' || !Number.isFinite(Date.parse(body.expiresAt)) ||
    typeof body.sessionId !== 'string' || !UUID_PATTERN.test(body.sessionId) ||
    typeof body.websocketPath !== 'string' || body.websocketPath.length > 500
  ) {
    throw new Error('TerminalTicketResult response violates the canonical wire contract');
  }

  const expectedPath = `/v1/workspaces/${encodeURIComponent(workspaceId)}/terminals/${body.sessionId}`;
  if (body.websocketPath !== expectedPath) {
    throw new Error('TerminalTicketResult websocketPath does not match its workspace and session');
  }

  return body as unknown as TerminalTicketResult;
}

/**
 * Build the server-defined handshake without putting the one-time ticket in a
 * URL, where browser history, proxies, or access logs could retain it.
 */
export function terminalTicketHandshake(ticket: TerminalTicketResult) {
  const authFrame: TerminalTicketAuthFrame = { ticket: ticket.ticket };
  return {
    websocketPath: ticket.websocketPath,
    subprotocol: 'inv-terminal-v1' as const,
    authFrame,
    firstFrame: JSON.stringify(authFrame),
  };
}

export async function issueTerminalTicket(
  workspaceId: string,
  input: TerminalTicketInput,
  signal?: AbortSignal,
): Promise<TerminalTicketResult> {
  if (!workspaceId) throw new Error('TerminalTicket workspaceId is required');
  if (!isCanonicalCommandUuid(input?.commandId)) {
    throw new Error('TerminalTicket commandId must be a canonical UUID');
  }
  const normalizedInput: TerminalTicketInput = { commandId: input.commandId.trim() };
  const options = signal
    ? { method: 'POST', body: JSON.stringify(normalizedInput), signal }
    : { method: 'POST', body: JSON.stringify(normalizedInput) };
  const response = await apiClient<unknown>(
    `/v1/workspaces/${encodeURIComponent(workspaceId)}/terminal-tickets`,
    options,
  );
  return parseTerminalTicketResult(response, workspaceId);
}
