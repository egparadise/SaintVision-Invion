/**
 * The server's time, carried forward by the monotonic clock. The PC's own date is never shown: it can
 * be wrong or be changed. It is only compared with the monotonic clock, which may stand still while the
 * PC sleeps. Once they disagree, or the window was away, the time is in doubt until the server answers
 * a request that was sent after that.
 */
const clocks = () => ({ wall: Date.now(), mono: performance.now() });
type Clocks = ReturnType<typeof clocks>;
export type ServerRead = Clocks & { generation: number };

const MAX_DISAGREEMENT_MS = 2000;
/** How far the kept time may run ahead of an answer: the Date header has no part of a second and is not instant. */
const MAX_AHEAD_MS = 2000;

let anchor: { serverMs: number; mono: number } | null = null;
let compared: Clocks = clocks();
let generation = 0;
let inDoubt = false;
const listeners = new Set<() => void>();

const disagree = (since: Clocks) => {
  const now = clocks();
  return Math.abs(now.wall - since.wall - (now.mono - since.mono)) > MAX_DISAGREEMENT_MS;
};

export function doubtServerClock(): void {
  if (!anchor) return; // Nothing has been taken from the server yet.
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

/** Nothing that approves may be sent while the time is in doubt. */
export function requireServerTime(): void {
  if (!checkServerClock()) throw new Error('남은 시간을 다시 확인하고 있어 승인을 보내지 않았습니다.');
}

/** 0 while the time can be trusted, otherwise a number that changes with every new doubt. */
export const serverClockDoubt = (): number => (inDoubt ? generation : 0);

export function onServerClockChange(listener: () => void): () => void {
  listeners.add(listener);
  return () => { listeners.delete(listener); };
}

/** Call just before a request is sent. */
export function beginServerRead(): ServerRead {
  checkServerClock();
  return { ...clocks(), generation };
}

/** Call when that request succeeded, with the Date header of its response. */
export function noteServerDate(header: string | null | undefined, read: ServerRead): void {
  checkServerClock();
  const date = Date.parse(header ?? '');
  // An answer to a request from before the doubt can be old, however late it arrives.
  if (!Number.isFinite(date) || read.generation !== generation || disagree(read)) return;
  // Counted from the sending, and to the end of the header's second: never show more time than is left.
  const kept = serverNow();
  const latest = date + 1000 + performance.now() - read.mono;
  if (!anchor || inDoubt || kept < date || kept > latest + MAX_AHEAD_MS) {
    anchor = { serverMs: date + 1000, mono: read.mono };
  }
  compared = clocks();
  if (!inDoubt) return;
  inDoubt = false;
  listeners.forEach((notify) => notify());
}

/** Falls back to the PC's date only until a response has carried a Date header. */
export function serverNow(): number {
  return anchor ? anchor.serverMs + performance.now() - anchor.mono : Date.now();
}

if (typeof document !== 'undefined') {
  document.addEventListener('visibilitychange', () => { if (!document.hidden) doubtServerClock(); });
}
