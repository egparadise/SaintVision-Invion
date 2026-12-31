import type { ProblemDetails } from '@/contracts/types';

/** The server's reason with its code. A NET- problem was made here from a foreign answer, whose body can be a web page. */
export function problemText({ status, code, detail, title }: ProblemDetails): string {
  if (code?.startsWith('NET-')) return `HTTP ${status}`;
  return `${detail || title || '이유 없음'} (${code || `HTTP ${status}`})`;
}
