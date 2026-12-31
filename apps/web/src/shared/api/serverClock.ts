/**
 * The server's time, carried forward by the monotonic clock. The PC's own date is never shown: it can
 * be wrong or be changed. It is only compared with the monotonic clock, which may stand still while the
 * PC sleeps. The time is in doubt at first, and again once the clocks disagree or the window was away.
 * Only a request made to ask for the time, sent after that, ends the doubt: any other answer may be old.
 */
const clocks = () => ({ wall: Date.now(), mono: performance.now() });
type Clocks = ReturnType<typeof clocks>;
export type ServerRead = Clocks & { generation: number; asksTime: boolean };

const MAX_DISAGREEMENT_MS = 2000;
let anchor: { serverMs: number; mono: number } | null = null;
let compared: Clocks = clocks();
let generation = 1;
let inDoubt = true;
const listeners = new Set<() => void>();

const disagree = (since: Clocks) => {
  const now = clocks();
  return Math.abs(now.wall - since.wall - (now.mono - since.mono)) > MAX_DISAGREEMENT_MS;
};

export function doubtServerClock(): void {
  generation += 1;
  inDoubt = true;
  compared = clocks();
  listeners.forEach((notify) => notify());
}

/** Looks at both clocks now; false while the time is in doubt. */
export function checkServerClock(): boolean {
  if (disagree(compared)) doubtServerClock();
  return !inDoubt;
}

/** Nothing was sent; what the user saw has to be read and reviewed again. */
export class ApprovalTimeError extends Error {}

/**
 * Asked before every request that approves. Returns the number of the time check in force; given the number from
 * the start of the approval, it also refuses when the time was in doubt in between, even if it is right again.
 */
export function requireServerTime(expiresAt: string | undefined, since?: number): number {
  if (!checkServerClock()) throw new ApprovalTimeError('남은 시간을 다시 확인하고 있어 승인을 보내지 않았습니다.');
  if (since !== undefined && since !== generation) {
    throw new ApprovalTimeError('승인하는 동안 시각을 다시 확인해 승인을 보내지 않았습니다. 내용을 다시 검토하세요.');
  }
  if (!(Date.parse(expiresAt ?? '') > serverNow())) {
    throw new ApprovalTimeError('승인 시간이 지났거나 확인되지 않아 승인을 보내지 않았습니다. 다시 검토하세요.');
  }
  return generation;
}

/** 0 while the time can be trusted, otherwise a number that changes with every new doubt. */
export const serverClockDoubt = (): number => (inDoubt ? generation : 0);

export function onServerClockChange(listener: () => void): () => void {
  listeners.add(listener);
  return () => { listeners.delete(listener); };
}

/** Call just before a request is sent. `asksTime` is only for a request that no cache may answer. */
export function beginServerRead(asksTime = false): ServerRead {
  checkServerClock();
  return { ...clocks(), generation, asksTime };
}

/** Call when that request succeeded, with the Date header of its response. */
export function noteServerDate(header: string | null | undefined, read: ServerRead): void {
  checkServerClock();
  const date = Date.parse(header ?? '');
  // An answer to a request from before the doubt can be old, however late it arrives.
  if (!Number.isFinite(date) || read.generation !== generation || disagree(read)) return;
  if (inDoubt && !read.asksTime) return;
  // An ordinary answer never turns the time back: its Date may be old. It only shows that the server is further on.
  if (inDoubt || serverNow() < date) {
    // Counted from the sending, and to the end of the header's second: never show more time than is left.
    anchor = { serverMs: date + 1000, mono: read.mono };
    compared = clocks();
  }
  if (!inDoubt) return;
  inDoubt = false;
  listeners.forEach((notify) => notify());
}

/** Meant only for a time that is not in doubt; before the first answer there is nothing but the PC's date. */
export function serverNow(): number {
  return anchor ? anchor.serverMs + performance.now() - anchor.mono : Date.now();
}

if (typeof document !== 'undefined') {
  document.addEventListener('visibilitychange', () => { if (!document.hidden) doubtServerClock(); });
}
