import { useEffect, useState } from 'react';
import { currentResumption, enqueueWorkspaceResume, fetchWorkspaceResume } from '@/shared/api/workspaceResume';
import { workspaceProblem } from '@/shared/api/workspaceProblem';
import type { WorkspaceResumptionView } from '../../../../../packages/contracts-ts/src';

export function ResumeProgress({projectId, runId, resumeId, refresh}: {
  projectId: string; runId: string; resumeId?: string; refresh?: () => void;
}) {
  const [view, setView] = useState<WorkspaceResumptionView>();
  const [error, setError] = useState('');
  const [pending, setPending] = useState(false);
  const [counter, setCounter] = useState(0);
  useEffect(() => {
    let alive = true;
    let timer: ReturnType<typeof setTimeout>;
    async function update() {
      try {
        let id = resumeId;
        if (!id) {
          const cursor = await currentResumption(projectId,runId);
          if (cursor.runId !== runId) throw new Error('실행 번호가 일치하지 않습니다.');
          id = cursor.preparedResumeId || cursor.sourceResumeId || undefined;
        }
        if (!alive || !id) return;
        const value = await fetchWorkspaceResume(projectId, runId, id);
        if (value.resumeId !== id || value.run.runId !== runId || value.workload.projectId !== projectId) {
          throw new Error('재개 기록이 현재 프로젝트와 일치하지 않습니다.');
        }
        if (!alive) return;
        setView(value);
        setError('');
        if (!['succeeded','failed','cancelled'].includes(value.run.state)) timer = setTimeout(update, 3000);
      } catch (reason) {
        if (alive) setError(workspaceProblem(reason, '재개 상태를 확인하지 못했습니다.'));
      }
    }
    void update();
    return () => { alive = false; clearTimeout(timer); };
  }, [projectId, runId, resumeId, counter]);
  const enqueue = async () => {
    if (pending || !view) return;
    setPending(true);
    try {
      await enqueueWorkspaceResume(projectId, runId, view);
      setCounter(n => n+1);
      refresh?.();
    } catch (reason) { setError(workspaceProblem(reason, '재개 요청 결과를 확인하지 못했습니다. 상태를 다시 조회하세요.')); }
    finally { setPending(false); }
  };
  if (!view && !error) return null;
  return <section aria-label="재개 상태" data-testid="resume-progress">
    {view && <><p>재개 {view.resumeId} · 실행 {view.run.attempt}차 · {view.run.state}</p>
      <p>승인 {view.approval?.approvalId} · {view.approval?.status}</p>
      {view.approval?.status === 'approved' && <button disabled={pending} data-testid="resume-enqueue" onClick={enqueue}>승인된 재개 실행</button>}
    </>}
    {error && <p role="alert">{error}</p>}
    <button onClick={() => setCounter(n => n+1)}>재개 상태 다시 확인</button>
  </section>;
}
