/**
 * The IDs of a start request whose answer has not arrived yet, kept across a reload so that pressing the
 * button again repeats the same request instead of creating a second Run and approval.
 *
 * Only random IDs and the hash of the input are stored: never the objective, file contents or a token.
 * The record belongs to one account and workspace. It is removed when the preparation is answered and at logout.
 */
export interface StartRequestIds {
  inputHash: string;
  createKey: string;
  prepareKey: string;
  startId: string;
  workloadId: string;
}

export interface StartRequestOwner {
  tenantId: string;
  accountId: string;
  projectId: string;
  workspaceId: string;
}

const PREFIX = 'inv.start-request:';
const FIELDS = ['inputHash', 'createKey', 'prepareKey', 'startId', 'workloadId'] as const;

// Used when the browser refuses sessionStorage: a repeat in the same page still reuses the IDs.
const memory = new Map<string, string>();

function nameOf(owner: StartRequestOwner): string {
  return PREFIX + JSON.stringify([owner.tenantId, owner.accountId, owner.projectId, owner.workspaceId]);
}

export function recallStartIds(owner: StartRequestOwner): StartRequestIds | null {
  const name = nameOf(owner);
  let raw = memory.get(name) ?? null;
  try { raw = sessionStorage.getItem(name) ?? raw; } catch { /* keep the value of this page */ }
  if (!raw) return null;
  try {
    const value = JSON.parse(raw);
    return FIELDS.every((field) => typeof value?.[field] === 'string' && value[field]) ? value : null;
  } catch {
    return null;
  }
}

export function rememberStartIds(owner: StartRequestOwner, ids: StartRequestIds): void {
  const name = nameOf(owner);
  const raw = JSON.stringify(Object.fromEntries(FIELDS.map((field) => [field, ids[field]])));
  memory.set(name, raw);
  try { sessionStorage.setItem(name, raw); } catch { /* the page's own copy remains */ }
}

export function forgetStartIds(owner: StartRequestOwner): void {
  const name = nameOf(owner);
  memory.delete(name);
  try { sessionStorage.removeItem(name); } catch { /* nothing was stored */ }
}

export function forgetAllStartIds(): void {
  memory.clear();
  try {
    Object.keys(sessionStorage).filter((name) => name.startsWith(PREFIX)).forEach((name) => sessionStorage.removeItem(name));
  } catch { /* nothing was stored */ }
}
