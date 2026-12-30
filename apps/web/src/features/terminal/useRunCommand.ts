import { useEffect, useState } from 'react';
import type { RunResultView } from '@/contracts/types';
import { ApiError, apiClient } from '@/shared/api/client';

export interface RunCommand { commandId: string | null; message: string | null }

const POLL_MS = 5000;
const ENDED = ['succeeded', 'failed', 'cancelled'];

/** A terminal attaches to the command the server is running for a Run, never to the Run number itself. */
export function useRunCommand(projectId: string | null | undefined, runId: string | null | undefined): RunCommand {
  const [found, setFound] = useState<RunCommand>({ commandId: null, message: null });
  useEffect(() => {
    if (!projectId || !runId) {
      setFound({ commandId: null, message: null });
      return;
    }
    let active = true;
    let timer: ReturnType<typeof setTimeout> | undefined;
    setFound({ commandId: null, message: '이 실행의 명령을 서버에서 찾는 중입니다.' });
    const read = async () => {
      let again = true;
      try {
        const result = await apiClient<RunResultView>(
          `/v1/projects/${encodeURIComponent(projectId)}/runs/${encodeURIComponent(runId)}/result`);
        if (!active) return;
        if (result.runId !== runId) throw new Error('scope');
        if (result.state === 'running' && result.commandId) {
          setFound({ commandId: result.commandId, message: null });
        } else if (ENDED.includes(result.state)) {
          again = false;
          // An open terminal keeps its last output; the server has already closed the connection.
          setFound((last) => ({ commandId: last.commandId, message: '끝난 실행이라 터미널에 연결할 수 없습니다.' }));
        } else {
          setFound((last) => ({ commandId: last.commandId, message: '실행이 기기에서 시작되면 터미널에 연결합니다.' }));
        }
      } catch (error) {
        if (!active) return;
        const status = error instanceof ApiError ? error.problem.status : null;
        again = status !== 401 && status !== 403;
        setFound((last) => ({
          commandId: again ? last.commandId : null,
          message: again ? '실행의 명령을 확인하지 못했습니다. 다시 확인합니다.' : '이 실행의 터미널을 열 권한이 없습니다.',
        }));
      }
      if (again) timer = setTimeout(read, POLL_MS);
    };
    void read();
    return () => { active = false; clearTimeout(timer); };
  }, [projectId, runId]);
  return found;
}
