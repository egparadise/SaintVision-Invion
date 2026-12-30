import { useEffect, useState } from 'react';
import { currentResumption, enqueueWorkspaceResume, fetchWorkspaceResume } from '@/shared/api/workspaceResume';
import { enqueueBinding, fetchBinding, releaseBinding, releaseUnboundLock } from '@/shared/api/businessResume';
import { workspaceProblem } from '@/shared/api/workspaceProblem';
import type { BusinessBindingView, WorkspaceResumptionView } from '../../../../../packages/contracts-ts/src';

export function ResumeProgress({projectId, runId, version, preparing, refresh}: {
  projectId: string; runId: string; version?: number; preparing?: boolean; refresh?: () => void;
}) {
  const [view, setView] = useState<WorkspaceResumptionView>();
  const [binding, setBinding] = useState<BusinessBindingView | null>(null);
  const [ownLock, setOwnLock] = useState<{ lockId: string; runVersion: number; sourceAttempt: number } | null>(null);
  const [error, setError] = useState('');
  const [pending, setPending] = useState(false);
  const [counter, setCounter] = useState(0);
  useEffect(() => {
    let alive = true;
    let timer: ReturnType<typeof setTimeout>;
    async function update() {
      try {
        // The server says which resume exists: a request made on this screen may have been refused or lost.
        const cursor = await currentResumption(projectId,runId);
        if (cursor.runId !== runId) throw new Error('실행 번호가 일치하지 않습니다.');
        const id = cursor.preparedResumeId || cursor.sourceResumeId;
        if (!alive) return;
        setOwnLock(cursor.editLock
          ? { lockId: cursor.editLock.lockId, runVersion: cursor.version, sourceAttempt: cursor.attempt } : null);
        if (!id) { setError(''); return; }
        const value = await fetchWorkspaceResume(projectId, runId, id);
        if (value.resumeId !== id || value.run.runId !== runId || value.workload.projectId !== projectId) {
          throw new Error('재개 기록이 현재 프로젝트와 일치하지 않습니다.');
        }
        const bound = value.bindingId ? await fetchBinding(projectId, runId, value.bindingId) : null;
        if (bound && bound.resumeId !== id) throw new Error('업무 연결이 이 재개와 다릅니다.');
        if (!alive) return;
        setView(value);
        setBinding(bound);
        setError('');
        if (!['succeeded','failed','cancelled'].includes(value.run.state)) timer = setTimeout(update, 3000);
      } catch (reason) {
        if (alive) setError(workspaceProblem(reason, '재개 상태를 확인하지 못했습니다.'));
      }
    }
    void update();
    return () => { alive = false; clearTimeout(timer); };
  }, [projectId, runId, version, preparing, counter]);
  const enqueue = async () => {
    if (pending || !view) return;
    setPending(true);
    try {
      if (view.bindingId) await enqueueBinding(projectId, runId, view.bindingId);
      else await enqueueWorkspaceResume(projectId, runId, view);
      setCounter(n => n+1);
      refresh?.();
    } catch (reason) { setError(workspaceProblem(reason, '재개 요청 결과를 확인하지 못했습니다. 상태를 다시 조회하세요.')); }
    finally { setPending(false); }
  };
  const release = async () => {
    if (pending || !binding) return;
    setPending(true);
    try {
      setBinding(await releaseBinding(projectId, runId, binding.bindingId));
      setError('');
    } catch (reason) { setError(workspaceProblem(reason, '편집 잠금을 풀었는지 확인하지 못했습니다. 상태를 다시 조회하세요.')); }
    finally { setPending(false); }
  };
  const releaseOwn = async () => {
    if (pending || !ownLock) return;
    setPending(true);
    try {
      await releaseUnboundLock(ownLock.lockId, { projectId, runId, ...ownLock });
      setOwnLock(null);
      setError('');
    } catch (reason) { setError(workspaceProblem(reason, '편집 잠금을 풀었는지 확인하지 못했습니다. 상태를 다시 조회하세요.')); }
    finally { setPending(false); }
  };
  if (!view && !error && !ownLock) return null;
  return <section aria-label="재개 상태" data-testid="resume-progress">
    {view && <><p>재개 {view.resumeId} · 실행 {view.run.attempt}차 · {view.run.state}</p>
      <p>승인 {view.approval?.approvalId} · {view.approval?.status}</p>
      {view.approval?.status === 'approved' && <button disabled={pending} data-testid="resume-enqueue" onClick={enqueue}>승인된 재개 실행</button>}
      {binding && !binding.releasedAt && <p data-testid="resume-edit-lock">
        이 재개의 입력으로 고정되어 작업공간 편집이 잠겨 있습니다.{' '}
        {binding.releaseAllowed
          ? <button disabled={pending} data-testid="resume-release-lock" onClick={release}>편집 잠금 풀기</button>
          : '실행이 멈추고 자원이 반납되면 풀 수 있습니다.'}
      </p>}
    </>}
    {ownLock && !preparing && <p data-testid="resume-unbound-lock">
      재개 준비가 중간에 멈춰 내가 건 편집 잠금이 남아 있습니다. 재개 준비를 다시 누르면 이어서 진행하고, 파일을 더 고치려면 잠금을 푸세요.{' '}
      <button disabled={pending} data-testid="resume-release-unbound-lock" onClick={releaseOwn}>편집 잠금 풀기</button>
    </p>}
    {error && <p role="alert">{error}</p>}
    <button onClick={() => setCounter(n => n+1)}>재개 상태 다시 확인</button>
  </section>;
}
