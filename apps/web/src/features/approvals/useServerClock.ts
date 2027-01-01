import { useCallback, useEffect, useState, useSyncExternalStore } from 'react';
import { apiClient } from '@/shared/api/client';
import { onServerClockChange, serverClockDoubt } from '@/shared/api/serverClock';

const ANSWER_TIMEOUT_MS = 10_000;
const RETRY_MS = 5_000;

/** Whether the time left may be shown. While it may not, asks the server at once and says when that failed. */
export function useServerClock(projectId: string | undefined, oneOperator = false) {
  const doubt = useSyncExternalStore(onServerClockChange, serverClockDoubt, serverClockDoubt);
  const [attempt, setAttempt] = useState(0);
  const [failedDoubt, setFailedDoubt] = useState(0);
  useEffect(() => {
    if (!doubt) return;
    let active = true;
    let again: ReturnType<typeof setTimeout>;
    const controller = new AbortController();
    const fail = () => {
      if (!active) return;
      active = false;
      setFailedDoubt(doubt);
      again = setTimeout(() => setAttempt((n) => n + 1), RETRY_MS); // The network often comes back after the PC.
    };
    const timer = setTimeout(() => { fail(); controller.abort(); }, ANSWER_TIMEOUT_MS);
    (oneOperator
      ? apiClient('/v1/operations/approval-mode', { signal: controller.signal, asksTime: true })
      : projectId
      ? apiClient(`/v1/projects/${encodeURIComponent(projectId)}/approvals?limit=1`, { signal: controller.signal, asksTime: true })
      : Promise.reject(new Error('no project'))
    ).catch(() => {}).then(() => {
      clearTimeout(timer);
      if (serverClockDoubt() === doubt) fail(); // An answer without a usable time is no success either.
    });
    return () => { active = false; clearTimeout(timer); clearTimeout(again); controller.abort(); };
  }, [doubt, attempt, projectId, oneOperator]);
  const retry = useCallback(() => { setFailedDoubt(0); setAttempt((n) => n + 1); }, []);
  return { trusted: doubt === 0, failed: doubt !== 0 && failedDoubt === doubt, retry };
}
