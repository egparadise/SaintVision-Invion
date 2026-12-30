import type { EditorFile } from '@/contracts/types';

/** `changed`: the server now holds other bytes than the edit started from. `deleted`: it no longer has the file. */
export type OpenFile = EditorFile & { conflict?: 'changed' | 'deleted' };

interface Draft { content: string; baseSha256: string }

/**
 * Unsaved text by checkout, so reopening a checkout or leaving the editor does not lose it.
 * Memory only: source code is never written to browser storage.
 */
const checkouts = new Map<string, Map<string, Draft>>();

const warnBeforeLeaving = (event: BeforeUnloadEvent) => { event.preventDefault(); };

function guard() {
  if (typeof window === 'undefined') return;
  window.removeEventListener('beforeunload', warnBeforeLeaving);
  if (checkouts.size > 0) window.addEventListener('beforeunload', warnBeforeLeaving);
}

export const draftScope = (projectId: string, runId: string, checkoutId: string) =>
  JSON.stringify([projectId, runId, checkoutId]);

export function readDraft(scope: string, path: string): Draft | undefined {
  return checkouts.get(scope)?.get(path);
}

export function keepDraft(scope: string, path: string, draft: Draft) {
  const files = checkouts.get(scope) ?? new Map<string, Draft>();
  files.set(path, draft);
  checkouts.set(scope, files);
  guard();
}

export function dropDraft(scope: string, path: string) {
  const files = checkouts.get(scope);
  files?.delete(path);
  if (files?.size === 0) checkouts.delete(scope);
  guard();
}

export function clearDrafts() {
  checkouts.clear();
  guard();
}

/** Lay unsaved text over what the server holds now. Nothing unsaved is dropped unless the server already has it. */
export function withDrafts(scope: string, server: EditorFile[]): OpenFile[] {
  const drafts = checkouts.get(scope);
  if (!drafts) return server;
  const files = server.map((file): OpenFile => {
    const draft = drafts.get(file.path);
    if (!draft) return file;
    if (draft.content === file.content) {
      dropDraft(scope, file.path);
      return file;
    }
    return {
      ...file, content: draft.content, isDirty: true,
      conflict: draft.baseSha256 === file.etag ? undefined : 'changed',
    };
  });
  const present = new Set(server.map((file) => file.path));
  for (const [path, draft] of drafts) {
    if (!present.has(path)) {
      files.push({
        path, name: path.split('/').pop() || path, language: 'plaintext',
        content: draft.content, etag: '', isDirty: true, conflict: 'deleted',
      });
    }
  }
  return files;
}
