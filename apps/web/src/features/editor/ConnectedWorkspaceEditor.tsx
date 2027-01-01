import React, { useRef, useState } from 'react';
import type { RemoteGitView } from '../../../../../packages/contracts-ts/src';
import type { WorkspaceEditView } from '@/contracts/types';
import { fetchWorkspaceEditView } from '@/shared/api/workspaceEditObservation';
import { MonacoWorkspaceEditor } from './MonacoWorkspaceEditor';
import { currentResumption, createWorkspaceResumeOperation, restoreWorkspaceCheckout } from '@/shared/api/workspaceResume';
import { ResumeAlreadyPreparedError, workspaceProblem } from '@/shared/api/workspaceProblem';
import { ApiError } from '@/shared/api/client';
import { NoAnswerError, within } from '@/shared/api/within';
import { GitReview } from './GitReview';
import { Button } from '@/shared/ui/Button';

/** The current attempt has one shared checkout: open it, or make it from the attempt's checkpoint. */
async function openCurrentCheckout(projectId: string, runId: string, workspaceId: string) {
  const read = async () => {
    const cursor = await currentResumption(projectId,runId);
    if (cursor.runId !== runId) throw new Error('run');
    if (cursor.preparedResumeId) throw new ResumeAlreadyPreparedError();
    return cursor;
  };
  const cursor = await read();
  if (cursor.checkoutId) return {checkoutId:cursor.checkoutId,attempt:cursor.attempt};
  const operation = await createWorkspaceResumeOperation({
    projectId,runId,runVersion:cursor.version,sourceAttempt:cursor.attempt,
  });
  if (workspaceId && operation.workload.workspaceId !== workspaceId) throw new Error('workspace');
  try {
    const restored = await restoreWorkspaceCheckout(operation);
    if (restored.runId !== runId || restored.checkoutId !== operation.checkoutId ||
        restored.workspaceId !== operation.workload.workspaceId) throw new Error('checkout');
    return {checkoutId:restored.checkoutId,attempt:cursor.attempt};
  } catch (reason) {
    if (!(reason instanceof ApiError) || reason.problem.status !== 409) throw reason;
    // Someone else may have opened it first; then theirs is the one to edit.
    const again = await read();
    if (!again.checkoutId || again.attempt !== cursor.attempt) throw reason;
    return {checkoutId:again.checkoutId,attempt:again.attempt};
  }
}

interface Props {projectId: string; workspaceId: string; runId?: string}

export function ConnectedWorkspaceEditor(props: Props) {
  return <EditorSession key={JSON.stringify([props.projectId,props.workspaceId,props.runId])} {...props} />;
}

function EditorSession({projectId, workspaceId, runId = ''}: Props) {
  const [run, setRun] = useState(runId);
  const [checkout, setCheckout] = useState('');
  const [loaded, setLoaded] = useState<{run: string; view: WorkspaceEditView; attempt?: number}>();
  const [proposed, setProposed] = useState<RemoteGitView>();
  // A read and a save of the same files never run at once: each waits until the other has ended.
  const taken = useRef(false);
  const [busy, setBusy] = useState(false);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState('');
  const open = async (e: React.FormEvent) => {
    e.preventDefault();
    if (taken.current) return;
    taken.current = true;
    setBusy(true);
    setError('');
    try {
      const id = run.trim();
      let checkoutId = checkout.trim();
      let attempt = loaded?.run === id && loaded.view.checkoutId === checkoutId ? loaded.attempt : undefined;
      if (!checkoutId) {
        ({checkoutId,attempt} = await within(openCurrentCheckout(projectId,id,workspaceId), 60));
        setCheckout(checkoutId);
      }
      const view = await within(fetchWorkspaceEditView(projectId,id,checkoutId), 30);
      if (workspaceId && view.snapshot.workspaceId !== workspaceId) throw new Error('workspace');
      setLoaded({run:id,view,attempt});
    } catch (reason) {
      setError(reason instanceof NoAnswerError ? `${reason.message} 잠시 뒤 다시 여세요.` : workspaceProblem(reason, '체크아웃을 열지 못했습니다. 프로젝트와 작업공간, 실행 번호를 확인하세요.'));
    } finally { taken.current = false; setBusy(false); }
  };
  return <div style={{overflow:'auto',height:'100%'}}>
    <form onSubmit={open}>
      <label>실행 번호 <input required value={run} disabled={busy} onChange={e => setRun(e.target.value)} /></label>
      <label>체크아웃 번호 <input placeholder="비우면 현재 차수에서 복원" value={checkout} disabled={busy} onChange={e => setCheckout(e.target.value)} /></label>
      <Button type="submit" size="sm" variant="secondary" disabled={busy || saving || !projectId || !run.trim()}>{checkout.trim() ? '체크아웃 열기' : '현재 차수의 파일 열기'}</Button>
      <span role="status" data-testid="workspace-waits">{saving ? ' 저장하는 동안에는 다시 열 수 없습니다. 잠시 기다리세요.'
        : busy && loaded ? ' 서버의 파일을 읽는 동안에는 고치거나 저장할 수 없습니다. 잠시 기다리세요.' : ''}</span>
    </form>
    {error && <p role="alert" data-testid="workspace-open-error">{error}</p>}
    {loaded?.attempt && <p role="status" data-testid="workspace-origin">
      실행 {loaded.attempt}차의 파일에서 만든 체크아웃입니다. 여기서 저장해도 실행 결과와 증거는 바뀌지 않습니다.
    </p>}
    <GitReview projectId={projectId} proposed={proposed}/>
    {loaded && <MonacoWorkspaceEditor key={loaded.run + loaded.view.checkoutId}
      projectId={projectId} workspaceId={loaded.view.snapshot.workspaceId} runId={loaded.run}
      checkoutId={loaded.view.checkoutId} initialView={loaded.view} currentRevision={loaded.view.revision}
      currentSha256={loaded.view.sha256} onProposed={setProposed} reading={busy} taken={taken} onSaving={setSaving}/>}
  </div>;
}
