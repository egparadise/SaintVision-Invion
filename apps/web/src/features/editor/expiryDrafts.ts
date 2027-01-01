import { apiClient } from '@/shared/api/client';
import { clearDrafts, detachDrafts, restoreCheckout } from './editorDrafts';

type StudioDraft = {
  project: string; workspace: string;
  files: { path: string; name: string; content: string }[];
  active: string | null; path: string; objective: string; base: Record<string, string>;
};

let editing: StudioDraft | undefined;
let waiting: StudioDraft | undefined;
let frozen: ReturnType<typeof detachDrafts> | undefined;
let identity: string | null = null;
let locked = false;

export function trackStudio(value: StudioDraft) {
  editing = value;
  return () => { if (editing === value) editing = undefined; };
}

export function forgetEdits() {
  editing = waiting = frozen = undefined;
  identity = null;
  locked = false;
  clearDrafts();
}

export function suspendEdits(owner: string | null) {
  if (!owner) { forgetEdits(); return; }
  const drafts = detachDrafts();
  if (drafts.size) frozen = drafts;
  if (editing) waiting = editing;
  editing = undefined;
  identity = owner;
  locked = !!(waiting || frozen?.size);
}

export function hasSuspendedEdits() { return locked; }

export async function mayEdit(project: string) {
  const value = await apiClient<{projectId: string; canRequest: boolean}>(
    `/v1/projects/${encodeURIComponent(project)}/permission`
  );
  return value.projectId === project && value.canRequest === true;
}

// Only after the normal session exchange, before mounting any editor.
export async function resumeEdits(owner: string | null) {
  if (!owner || owner !== identity) { forgetEdits(); return; }
  const pending = frozen;
  const studio = waiting;
  const allowed = new Map<string, boolean>();
  const projects = new Set<string>();
  if (studio) projects.add(studio.project);
  pending?.forEach((_, scope) => projects.add(JSON.parse(scope)[0]));
  for (const project of projects) {
    if (owner !== identity || pending !== frozen || studio !== waiting) return;
    allowed.set(project, await mayEdit(project).catch(() => false));
  }
  if (owner !== identity || pending !== frozen || studio !== waiting) return;
  if (studio && !allowed.get(studio.project)) waiting = undefined;
  pending?.forEach((files, scope) => {
    if (allowed.get(JSON.parse(scope)[0])) restoreCheckout(scope, files);
  });
  frozen = undefined;
  locked = false;
}

export function waitingFor(project: string, workspace: string) {
  return !locked && waiting?.project === project && waiting.workspace === workspace;
}

export function takeStudio(project: string, workspace: string) {
  if (!waitingFor(project, workspace)) return;
  const draft = waiting;
  waiting = undefined;
  return draft;
}
