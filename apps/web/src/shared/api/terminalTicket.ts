import { validateTerminalBrowserOutput } from '@/contracts/core-schema-validators.generated';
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
/**
 * Runtime-validate a canonical TerminalBrowserOutput frame against
 * contracts/v1alpha1/core.schema.json#/$defs/TerminalBrowserOutput
 * and optionally verify it binds to expectedSessionId.
 */
export function isValidTerminalBrowserOutput(
  value: unknown,
  expectedSessionId?: string,
): value is CanonicalTerminalBrowserOutput {
  if (!validateTerminalBrowserOutput(value)) return false;
  if (expectedSessionId !== undefined) {
    if (!UUID_PATTERN.test(expectedSessionId) || value.sessionId !== expectedSessionId) {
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
  | 'starting'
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

/** AUTH-0070 covers many different refusals; only the server's own reason tells them apart. */
const TERMINAL_REFUSALS: Record<string, string> = {
  'Current terminal requester required': '이 명령의 실행을 요청한 사람만 터미널을 열 수 있습니다.',
  'Original terminal execution must still be running': '이 실행은 지금 실행 중이 아닙니다. 실행 중인 다른 실행을 고르거나 새로 실행하세요.',
  'Terminal attempt has been superseded': '이 명령은 지난 실행 시도의 것입니다. 실행을 다시 골라 지금 시도의 명령을 쓰세요.',
  'Terminal Node is unavailable': '이 실행의 기기를 지금 쓸 수 없습니다. 기기 상태를 확인하세요.',
  'Renewable execution is not running': '기기에서 이 실행이 이미 끝났거나 실행 상태를 유지하지 못하고 있습니다.',
  'Terminal execution deadline reached': '이 실행에 허용된 시간이 끝났습니다. 새로 실행해야 합니다.',
  'Command has no explicit terminal capability': '이 실행은 터미널 없이 시작됐습니다. 터미널을 켜고 새로 실행해야 합니다.',
  'Exact configured browser Origin required': '이 주소로 연 화면에서는 터미널을 쓸 수 없습니다. 운영자가 안내한 주소로 접속하세요.',
  'Terminal identity expired': '로그인 시간이 끝났습니다. 다시 로그인하세요.',
};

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
    // The only refusal that means "not yet": the server reports a permission or an ended Run as AUTH-0070.
    if (code === 'NODE-0030' && problem.retryable) {
      return {
        code,
        status,
        category: 'starting',
        message: '기기에서 실행이 시작됐다는 확인을 아직 받지 못했습니다.',
        retryable: true,
      };
    }
    if (code === 'AUTH-0070') {
      const help = Object.hasOwn(TERMINAL_REFUSALS, detail) ? TERMINAL_REFUSALS[detail] : null;
      return {
        code,
        status,
        category: 'auth_expired',
        message: help ? `[AUTH-0070]: ${help} (${detail})` : `[AUTH-0070 터미널 열기 거부]: ${detail}`,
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

export const STARTING_RETRY_MS = 2000;
export const STARTING_ATTEMPTS = 20;

const pause = (ms: number, signal: AbortSignal) => new Promise<void>((resolve) => {
  const done = () => { clearTimeout(timer); signal.removeEventListener('abort', done); resolve(); };
  const timer = setTimeout(done, ms);
  signal.addEventListener('abort', done);
});

/** Ask again only while the server says the execution is still starting; every other refusal is final. */
export async function issueTicketOnceStarted(
  workspaceId: string,
  input: TerminalTicketInput,
  signal: AbortSignal,
  onWaiting: () => void,
): Promise<TerminalTicketResult> {
  for (let attempt = 1; ; attempt += 1) {
    try {
      return await issueTerminalTicket(workspaceId, input, signal);
    } catch (error) {
      if (attempt >= STARTING_ATTEMPTS || signal.aborted || classifyTerminalProblem(error).category !== 'starting') throw error;
      if (attempt === 1) onWaiting();
      await pause(STARTING_RETRY_MS, signal);
      if (signal.aborted) throw error;
    }
  }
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
