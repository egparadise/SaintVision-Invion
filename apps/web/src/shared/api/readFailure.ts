import { ApiError } from './client';

/**
 * Why a list could not be read. Only 'unreachable' is a connection problem: with the other two the server was
 * reached and answered. A refusal for want of permission must not send anyone looking at cables.
 */
export type ReadFailure = 'forbidden' | 'answered' | 'unreachable';

export function readFailure(error: unknown, timedOut = false): ReadFailure {
  if (timedOut) return 'unreachable';
  if (error instanceof ApiError) return error.problem.status === 403 ? 'forbidden' : 'answered';
  // fetch itself throws a TypeError when no answer came; anything else is an answer that could not be used.
  return error instanceof TypeError ? 'unreachable' : 'answered';
}

/** The server's code and words. */
export function readFailureDetail(error: unknown, fallback: string): string {
  if (error instanceof ApiError) {
    const { code, detail, title, traceId } = error.problem;
    return `[${code}] ${detail || title} (traceId: ${traceId})`;
  }
  return fallback;
}

/** One sentence for a list that has nothing to show. `what` ends with its object particle. */
export function readFailureText(failure: ReadFailure, what: string, detail: string | null | undefined): string {
  const said = detail || '이유 미확인';
  if (failure === 'forbidden') {
    return `이 계정에는 ${what} 볼 권한이 없습니다. 서버와의 연결 문제가 아닙니다. 필요하면 프로젝트 관리자에게 권한을 요청하세요. (${said})`;
  }
  return `${failure === 'unreachable' ? '서버와 통신할 수 없어' : '서버가 요청을 처리하지 못해'} ${what} 조회하지 못했습니다 (${said}).`;
}
