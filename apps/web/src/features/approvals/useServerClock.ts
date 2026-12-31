import { useCallback, useEffect, useState, useSyncExternalStore } from 'react';
import { apiClient } from '@/shared/api/client';
import { onServerClockChange, serverClockDoubt } from '@/shared/api/serverClock';

const ANSWER_TIMEOUT_MS = 10_000;

/** Whether the time left may be shown. While it may not, asks the server at once and says when that failed. */
export function useServerClock(projectId: string | undefined) {
  const doubt = useSyncExternalStore(onServerClockChange, serverClockDoubt, serverClockDoubt);
  const [attempt, setAttempt] = useState(0);
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    setFailed(false);
    if (!doubt) return;
    let active = true;
    const fail = () => { if (active) setFailed(true); };
    const controller = new AbortController();
    const timer = setTimeout(() => { fail(); controller.abort(); }, ANSWER_TIMEOUT_MS);
    // Any answer without a usable time leaves the doubt, so an answer alone is not a success.
    (projectId
      ? apiClient(`/v1/projects/${encodeURIComponent(projectId)}/approvals?limit=1`, { signal: controller.signal, cache: 'no-store' })
      : Promise.reject(new Error('no project'))
    ).catch(() => {}).then(() => {
      clearTimeout(timer);
      if (serverClockDoubt() === doubt) fail();
    });
    return () => { active = false; clearTimeout(timer); controller.abort(); };
  }, [doubt, attempt, projectId]);
  const retry = useCallback(() => setAttempt((n) => n + 1), []);
  return { trusted: doubt === 0, failed: doubt !== 0 && failed, retry };
}
