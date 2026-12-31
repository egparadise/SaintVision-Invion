/**
 * The server's time, carried forward by the monotonic clock. The PC's own date is not trusted:
 * it can be wrong or be changed while the page is open.
 */
let anchor: { serverMs: number; at: number } | null = null;

/** Smaller differences are only the whole-second Date header and network delay, and would make a countdown jump. */
const TOLERANCE_MS = 3000;

/** Call when a response arrives, with its Date header. */
export function noteServerDate(header: string | null | undefined): void {
  // The header drops the part of a second, so take the end of it: never show more time than is left.
  const serverMs = Date.parse(header ?? '') + 1000;
  if (!Number.isFinite(serverMs)) return;
  // The monotonic clock may stand still while the PC sleeps; the first response after that corrects it.
  if (!anchor || Math.abs(serverMs - serverNow()) > TOLERANCE_MS) anchor = { serverMs, at: performance.now() };
}

/** Falls back to the PC's date only until a response has carried a Date header. */
export function serverNow(): number {
  return anchor ? anchor.serverMs + performance.now() - anchor.at : Date.now();
}
