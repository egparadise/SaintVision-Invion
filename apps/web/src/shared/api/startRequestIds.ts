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

/** A model run this account prepared here, so its screen can go on after another screen was opened. IDs only. */
export interface ModelRunRecord {
  runId: string;
  parentRunId: string | null;
  generation: number;
  nodeId: string;
  /** Whether the user named the node; otherwise the server placed the run. */
  nodeChosen: boolean;
  reservedUntil: string | null;
}

const recordName = (scope: Omit<StartRequestOwner, 'workspaceId'>) =>
  PREFIX + JSON.stringify(['model-runs', scope.tenantId, scope.accountId, scope.projectId]);

export function modelRunRecords(scope: Omit<StartRequestOwner, 'workspaceId'>): ModelRunRecord[] {
  const name = recordName(scope);
  let raw = memory.get(name) ?? null;
  try { raw = sessionStorage.getItem(name) ?? raw; } catch { /* keep the value of this page */ }
  try {
    const value = JSON.parse(raw ?? '[]');
    return Array.isArray(value) ? value.filter((item) => typeof item?.runId === 'string') : [];
  } catch {
    return [];
  }
}

export function rememberModelRun(scope: Omit<StartRequestOwner, 'workspaceId'>, record: ModelRunRecord): void {
  const name = recordName(scope);
  const raw = JSON.stringify([...modelRunRecords(scope).filter((item) => item.runId !== record.runId), record].slice(-20));
  memory.set(name, raw);
  try { sessionStorage.setItem(name, raw); } catch { /* the page's own copy remains */ }
}
