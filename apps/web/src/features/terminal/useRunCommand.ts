import { useEffect, useState } from 'react';
import type { RunResultView } from '@/contracts/types';
import { ApiError, apiClient } from '@/shared/api/client';
import { awaitsReceipt, finishedRunText } from '../runs/stopReceipt';

export interface RunCommand {
  commandId: string | null;
  message: string | null;
  /** How the server says the Run ended, exit code included. Null until the server says it ended. */
  ended: string | null;
  cancelled: boolean;
}

const POLL_MS = 5000;
const ENDED = ['succeeded', 'failed', 'cancelled'];

const NOTHING: RunCommand = { commandId: null, message: null, ended: null, cancelled: false };

/** A terminal attaches to the command the server is running for a Run, never to the Run number itself. */
export function useRunCommand(projectId: string | null | undefined, runId: string | null | undefined): RunCommand {
  const [state, setState] = useState<RunCommand & { runId: string | null }>({ ...NOTHING, runId: null });
  useEffect(() => {
    const setFound = (next: RunCommand | ((last: RunCommand) => RunCommand)) => setState((last) => (
      { ...(typeof next === 'function' ? next(last) : next), runId: runId ?? null }));
    if (!projectId || !runId) {
      setFound(NOTHING);
      return;
    }
    let active = true;
    let timer: ReturnType<typeof setTimeout> | undefined;
    setFound({ commandId: null, message: '이 실행의 명령을 서버에서 찾는 중입니다.', ended: null, cancelled: false });
    const read = async () => {
      let again = true;
      try {
        const result = await apiClient<RunResultView>(
          `/v1/projects/${encodeURIComponent(projectId)}/runs/${encodeURIComponent(runId)}/result`);
        if (!active) return;
        if (result.runId !== runId) throw new Error('scope');
        if (result.state === 'running' && result.commandId) {
          setFound({ commandId: result.commandId, message: null, ended: null, cancelled: false });
        } else if (ENDED.includes(result.state)) {
          // The receipt with the exit code can reach the server after the Run itself ended.
          again = awaitsReceipt(result);
          // An open terminal keeps its last output; the server has already closed the connection.
          setFound((last) => ({
            commandId: last.commandId, message: '끝난 실행이라 터미널에 연결할 수 없습니다.', ended: finishedRunText(result),
            cancelled: result.state === 'cancelled',
          }));
        } else {
          setFound((last) => ({ commandId: last.commandId, message: '실행이 기기에서 시작되면 터미널에 연결합니다.', ended: null, cancelled: false }));
        }
      } catch (error) {
        if (!active) return;
        const status = error instanceof ApiError ? error.problem.status : null;
        again = status !== 401 && status !== 403;
        setFound((last) => ({
          commandId: again ? last.commandId : null,
          message: again ? '실행의 명령을 확인하지 못했습니다. 다시 확인합니다.' : '이 실행의 터미널을 열 권한이 없습니다.',
          ended: again ? last.ended : null,
          cancelled: again && last.cancelled,
        }));
      }
      if (again) timer = setTimeout(read, POLL_MS);
    };
    void read();
    return () => { active = false; clearTimeout(timer); };
  }, [projectId, runId]);
  // Until the effect ran for a newly picked Run, the state still describes the earlier one.
  return state.runId === (runId ?? null) ? state : NOTHING;
}
