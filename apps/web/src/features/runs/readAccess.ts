import { useRef } from 'react';
import { ApiError, isRouteNotFoundError } from '@/shared/api/client';

/** The server will not show this Run to this person now: signed out, not permitted, or not found for them. */
export interface AccessLoss {
  status: 401 | 403 | 404;
  text: string;
}

const LOST: Record<AccessLoss['status'], string> = {
  401: '로그인이 만료되었습니다. 다시 로그인한 뒤 확인하세요. 이전에 읽은 내용은 표시하지 않습니다.',
  403: '볼 권한이 없습니다. 이전에 읽은 내용은 표시하지 않습니다.',
  404: '이 실행을 찾을 수 없습니다. 이전에 읽은 내용은 표시하지 않습니다.',
};

/**
 * The server checks the Run first and answers these only to someone who may see it: one part of the Run is
 * not there. Every other 404 the server gives is taken as the Run itself being out of reach. A 404 without the
 * server's own code comes from something in front of it, such as a proxy during an update: a failed read.
 */
const PART_IS_ABSENT = [
  'No sealed record for this run.',
  'No context bundle for this run.',
  'No such pinned artifact.',
  'Committed output file unavailable',
];

export function accessLoss(error: unknown): AccessLoss | null {
  const given = error as { status?: number; detail?: string; problem?: { status?: number; detail?: string; code?: string } } | null;
  const problem = error instanceof ApiError ? error.problem : given?.problem;
  const status = problem?.status ?? given?.status;
  if (status !== 401 && status !== 403 && status !== 404) return null;
  if (status === 404 && isRouteNotFoundError(problem ? { problem } : given)) return null;
  if (status === 404 && problem?.code === 'RES-0004' && PART_IS_ABSENT.includes(problem.detail ?? '')) return null;
  return { status, text: LOST[status] };
}

/** Called when a read starts. What it returns says whether that read's answer may still be used. */
export type StartRead = () => () => boolean;

/**
 * One count per Run of how often access to it was lost, shared by everything on the page that reads the Run.
 * An answer asked for before a loss must not bring back what the loss removed, however late it arrives.
 */
export function useReadAccess(owner: string): { startRead: StartRead; endReads: () => void } {
  const losses = useRef(new Map<string, number>());
  const count = () => losses.current.get(owner) ?? 0;
  return {
    startRead: () => {
      const at = count();
      return () => count() === at;
    },
    endReads: () => { losses.current.set(owner, count() + 1); },
  };
}
