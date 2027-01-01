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
let denied = false;

export function takeDeniedNotice() {
  const result = denied;
  denied = false;
  return result;
}

function warn(event: BeforeUnloadEvent) {
  if (editing || waiting || frozen?.size) event.preventDefault();
}
function guard() {
  window.removeEventListener('beforeunload', warn);
  if (editing || waiting || frozen?.size) window.addEventListener('beforeunload', warn);
}

export function trackStudio(value: StudioDraft) {
  editing = value;
  guard();
  return () => { if (editing === value) editing = undefined; guard(); };
}

export function forgetEdits() {
  editing = waiting = frozen = undefined;
  identity = null;
  locked = false;
  denied = false;
  guard();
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
  guard();
}

export function hasSuspendedEdits() { return locked; }

export async function mayEdit(project: string, provisional?: string) {
  const value = await apiClient<{projectId: string; canRequest: boolean}>(
    `/v1/projects/${encodeURIComponent(project)}/permission`,
    { method: 'GET', signal: AbortSignal.timeout(10_000), ...(provisional && {headers: {Authorization: `Bearer ${provisional}`}}) }
  );
  if (value.projectId !== project || typeof value.canRequest !== 'boolean') throw new Error('권한 응답을 확인하지 못했습니다.');
  return value.canRequest;
}

// Only after the normal session exchange, before mounting any editor.
export async function resumeEdits(owner: string | null, provisional?: string, expiresAt?: number, active = () => true) {
  if (!locked || !active()) return false;
  if (!owner || owner !== identity) { forgetEdits(); return true; }
  const pending = frozen;
  const studio = waiting;
  const allowed = new Map<string, boolean>();
  const projects = new Set<string>();
  if (studio) projects.add(studio.project);
  pending?.forEach((_, scope) => projects.add(JSON.parse(scope)[0]));
  for (const project of projects) {
    if (!active() || owner !== identity || pending !== frozen || !locked) return false;
    try {
      allowed.set(project, await mayEdit(project, provisional));
    } catch (error) {
      const status = (error as { problem?: { status?: number } })?.problem?.status;
      if (status === 403 || status === 404) allowed.set(project, false);
      else throw new Error('프로젝트 권한을 확인하지 못했습니다. 편집은 잠겨 있습니다. 다시 로그인하거나 버리세요.', { cause: error });
    }
    if (!active() || owner !== identity || pending !== frozen || !locked) return false;
    if (!allowed.get(project)) {
      denied = true;
      if (studio?.project === project && waiting === studio) waiting = undefined;
      pending?.forEach((_, scope) => { if (JSON.parse(scope)[0] === project) pending.delete(scope); });
    }
  }
  if (!active() || owner !== identity || pending !== frozen || !locked) return false;
  if (expiresAt !== undefined && expiresAt <= Date.now() / 1000) throw new Error('로그인 시간이 지났습니다. 다시 시도하세요.');
  pending?.forEach((files, scope) => {
    if (allowed.get(JSON.parse(scope)[0])) restoreCheckout(scope, files);
  });
  frozen = undefined;
  locked = false;
  guard();
  return true;
}

export function waitingFor(project: string, workspace: string) {
  return !locked && waiting?.project === project && waiting.workspace === workspace;
}

export function takeStudio(project: string, workspace: string) {
  if (!waitingFor(project, workspace)) return;
  const draft = waiting;
  waiting = undefined;
  guard();
  return draft;
}
