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

/** Answers of one subject replace each other: cancelling a Run and all its shards is one request to the server. */
type Subject = 'resume' | 'retry' | 'cancel' | 'reclaim' | 'download';
const subjectOf = (task: RunTask): Subject => (task === 'cancel-shards' ? 'cancel' : task);

/** What came while the Run was not open. `check` is the last look at the server for it. */
interface Waiting { answer: RunAnswer; check: number }

interface Opened {
  /** What the answer still says by what the server holds now; null when the server shows otherwise. */
  recheck: (answer: RunAnswer) => Promise<RunAnswer | null>;
  show: (answer: RunAnswer) => void;
}

export interface RunRequest { key: string; task: RunTask; order: number }

const tasks = new Map<string, string>();
const watchers = new Set<() => void>();
const opened = new Map<string, Opened>();
const waiting = new Map<string, Waiting>();
const newest = new Map<string, number>();
let count = 0;

const slot = (key: string, task: RunTask) => `${subjectOf(task)} ${key}`;

export const runKey = (projectId: string | undefined, runId: string) => JSON.stringify([sessionOwner(), projectId ?? null, runId]);

function setTask(key: string, task: RunTask, value?: string): void {
  if (value === undefined) tasks.delete(`${task} ${key}`);
  else tasks.set(`${task} ${key}`, value);
  watchers.forEach((changed) => changed());
}

/** A new request takes the place of what earlier ones on the same subject had to say. */
export function beginRunTask(key: string, task: RunTask, value: string): RunRequest {
  const order = ++count;
  newest.set(slot(key, task), order);
  waiting.delete(slot(key, task));
  setTask(key, task, value);
  return { key, task, order };
}

export const endRunTask = ({ key, task }: RunRequest): void => setTask(key, task);

const watch = (changed: () => void) => {
  watchers.add(changed);
  return () => { watchers.delete(changed); };
};

/** What is under way for this Run, no matter which screen asked for it. */
export function useRunTask(key: string, task: RunTask): string | undefined {
  return useSyncExternalStore(watch, () => tasks.get(`${task} ${key}`));
}

export function answerRun({ key, task, order }: RunRequest, answer: RunAnswer): void {
  // A cancel the server took stays true whatever was asked for since.
  if (answer.kind !== 'cancel-sent' && newest.get(slot(key, task)) !== order) return;
  const detail = opened.get(key);
  if (detail) detail.show(answer);
  // That a cancel was sent is seen in the state of the Run.
  else if (answer.kind !== 'cancel-sent') waiting.set(slot(key, task), { answer, check: 0 });
}

const SUBJECTS: Subject[] = ['resume', 'retry', 'cancel', 'reclaim', 'download'];

/**
 * Gives the answers of this Run to the detail that shows it. One that waited is compared with the
 * server first, and waits on until a detail that is still open has it: every opening looks again,
 * the last look counts, and a request made in the meantime ends it.
 */
export function openRun(key: string, detail: Opened): () => void {
  opened.set(key, detail);
  for (const subject of SUBJECTS) {
    const name = `${subject} ${key}`;
    const held = waiting.get(name);
    if (!held) continue;
    const check = ++count;
    held.check = check;
    void detail.recheck(held.answer).then((now) => {
      if (waiting.get(name) !== held || held.check !== check || opened.get(key) !== detail) return;
      waiting.delete(name);
      if (now) detail.show(now);
    });
  }
  return () => { if (opened.get(key) === detail) opened.delete(key); };
}
