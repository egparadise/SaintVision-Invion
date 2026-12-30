import React, { useState } from 'react';
import type { RemoteGitView } from '../../../../../packages/contracts-ts/src';
import type { WorkspaceEditView } from '@/contracts/types';
import { fetchWorkspaceEditView } from '@/shared/api/workspaceEditObservation';
import { MonacoWorkspaceEditor } from './MonacoWorkspaceEditor';
import { currentResumption, createWorkspaceResumeOperation, restoreWorkspaceCheckout } from '@/shared/api/workspaceResume';
import { ResumeAlreadyPreparedError, workspaceProblem } from '@/shared/api/workspaceProblem';
import { GitReview } from './GitReview';
import { Button } from '@/shared/ui/Button';

interface Props {projectId: string; workspaceId: string; runId?: string}

export function ConnectedWorkspaceEditor(props: Props) {
  return <EditorSession key={JSON.stringify([props.projectId,props.workspaceId,props.runId])} {...props} />;
}

function EditorSession({projectId, workspaceId, runId = ''}: Props) {
  const [run, setRun] = useState(runId);
  const [checkout, setCheckout] = useState('');
  const [loaded, setLoaded] = useState<{run: string; view: WorkspaceEditView}>();
  const [proposed, setProposed] = useState<RemoteGitView>();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const open = async (e: React.FormEvent) => {
    e.preventDefault();
    if (busy) return;
    setBusy(true);
    setError('');
    try {
      const id = run.trim();
      let checkoutId = checkout.trim();
      if (!checkoutId) {
        const cursor = await currentResumption(projectId,id);
        if (cursor.runId !== id) throw new Error('run');
        if (cursor.preparedResumeId) throw new ResumeAlreadyPreparedError();
        const operation = await createWorkspaceResumeOperation({
          projectId,runId:id,runVersion:cursor.version,sourceAttempt:cursor.attempt,
        });
        if (workspaceId && operation.workload.workspaceId !== workspaceId) throw new Error('workspace');
        const restored = await restoreWorkspaceCheckout(operation);
        if (restored.runId !== id || restored.checkoutId !== operation.checkoutId ||
            restored.workspaceId !== operation.workload.workspaceId) throw new Error('checkout');
        checkoutId = restored.checkoutId;
        setCheckout(checkoutId);
      }
      const view = await fetchWorkspaceEditView(projectId,id,checkoutId);
      if (workspaceId && view.snapshot.workspaceId !== workspaceId) throw new Error('workspace');
      setLoaded({run:run.trim(),view});
    } catch (reason) {
      setError(workspaceProblem(reason, '체크아웃을 열지 못했습니다. 프로젝트와 작업공간, 실행 번호를 확인하세요.'));
    } finally { setBusy(false); }
  };
  return <div style={{overflow:'auto',height:'100%'}}>
    <form onSubmit={open}>
      <label>실행 번호 <input required value={run} disabled={busy} onChange={e => setRun(e.target.value)} /></label>
      <label>체크아웃 번호 <input placeholder="비우면 현재 차수에서 복원" value={checkout} disabled={busy} onChange={e => setCheckout(e.target.value)} /></label>
      <Button type="submit" size="sm" variant="secondary" disabled={busy || !projectId || !run.trim()}>{checkout.trim() ? '체크아웃 열기' : '현재 체크포인트에서 새 체크아웃 만들기'}</Button>
    </form>
    {error && <p role="alert" data-testid="workspace-open-error">{error}</p>}
    <GitReview projectId={projectId} proposed={proposed}/>
    {loaded && <MonacoWorkspaceEditor key={loaded.run + loaded.view.checkoutId}
      projectId={projectId} workspaceId={loaded.view.snapshot.workspaceId} runId={loaded.run}
      checkoutId={loaded.view.checkoutId} initialView={loaded.view} currentRevision={loaded.view.revision}
      currentSha256={loaded.view.sha256} onProposed={setProposed}/>}
  </div>;
}
