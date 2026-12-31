import { useSyncExternalStore } from 'react';
import type { ModelRetryPrepareResult } from '@/contracts/types';
import { sessionOwner } from '@/shared/api/sessionOwner';

/**
 * The server goes on with what was asked for a Run after its detail is closed or another Run is
 * opened. What is under way and what came back is therefore kept outside the screen, under the
 * account and the Run it was asked for, until that Run is open again.
 */
export type RunAnswer =
  | { kind: 'resume'; message: string; failed: boolean; resumeId?: string }
  | { kind: 'retry'; result: ModelRetryPrepareResult }
  | { kind: 'retry-failed'; message: string }
  | { kind: 'cancel-sent' }
  | { kind: 'cancel-failed'; message: string; detail: string; denied: boolean }
  | { kind: 'shard-cancel-failed'; message: string }
  | { kind: 'download-failed'; message: string };

export type RunTask = 'resume' | 'retry' | 'cancel' | 'cancel-shards' | 'reclaim' | 'download';

/** `late` is an answer that came while the Run was not open; the server may have moved on since. */
type Show = (answer: RunAnswer, late: boolean) => void;

const tasks = new Map<string, string>();
const watchers = new Set<() => void>();
const opened = new Map<string, Show>();
const waiting = new Map<string, RunAnswer[]>();

export const runKey = (projectId: string | undefined, runId: string) => JSON.stringify([sessionOwner(), projectId ?? null, runId]);

export function setRunTask(key: string, task: RunTask, value?: string): void {
  if (value === undefined) tasks.delete(`${task} ${key}`);
  else tasks.set(`${task} ${key}`, value);
  watchers.forEach((changed) => changed());
}

const watch = (changed: () => void) => {
  watchers.add(changed);
  return () => { watchers.delete(changed); };
};

/** What is under way for this Run, no matter which screen asked for it. */
export function useRunTask(key: string, task: RunTask): string | undefined {
  return useSyncExternalStore(watch, () => tasks.get(`${task} ${key}`));
}

export function answerRun(key: string, answer: RunAnswer): void {
  const show = opened.get(key);
  if (show) show(answer, false);
  else keepAnswer(key, answer);
}

export function keepAnswer(key: string, answer: RunAnswer): void {
  // That a cancel was sent is seen in the state of the Run.
  if (answer.kind === 'cancel-sent') return;
  waiting.set(key, [...(waiting.get(key) ?? []).filter((one) => one.kind !== answer.kind), answer]);
}

/** Gives the answers of this Run to the detail that shows it, first the ones that waited for it. */
export function openRun(key: string, show: Show): () => void {
  opened.set(key, show);
  const late = waiting.get(key) ?? [];
  waiting.delete(key);
  late.forEach((answer) => show(answer, true));
  return () => { if (opened.get(key) === show) opened.delete(key); };
}
