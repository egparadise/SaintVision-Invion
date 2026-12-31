import { useEffect, useState } from 'react';
import { ApiError } from '@/shared/api/client';

export interface ProjectList<T> {
  items: T[] | null;
  error: string;
}

export function readProblem(error: unknown): string {
  if (!(error instanceof ApiError)) return error instanceof Error ? error.message : '알 수 없는 오류입니다.';
  if (error.problem.status === 403) return `[${error.problem.code}] 이 프로젝트의 기록을 볼 권한이 없습니다.`;
  return `[${error.problem.code}] ${error.problem.detail}`;
}

/**
 * Reads one list while `source` is set. The answer is kept with the source it was read for, so a list
 * from the previous project can never be shown or chosen under the next one.
 */
export function useProjectList<T>(
  source: string, load: (source: string, signal: AbortSignal) => Promise<T[]>, revision?: unknown,
): ProjectList<T> {
  const [read, setRead] = useState<{ source: string; items: T[] | null; error: string } | null>(null);
  useEffect(() => {
    if (!source) return;
    const control = new AbortController();
    const finish = (items: T[] | null, error: string) => {
      if (!control.signal.aborted) setRead({ source, items, error });
    };
    load(source, control.signal).then((items) => finish(items, ''), (error) => finish(null, readProblem(error)));
    return () => control.abort();
  }, [source, load, revision]);
  return source && read?.source === source ? { items: read.items, error: read.error } : { items: null, error: '' };
}
