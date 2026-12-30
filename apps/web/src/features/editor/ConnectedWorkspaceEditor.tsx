import React, { useState } from 'react';
import type { RemoteGitView } from '../../../../../packages/contracts-ts/src';
import type { WorkspaceEditView } from '@/contracts/types';
import { fetchWorkspaceEditView } from '@/shared/api/workspaceEditObservation';
import { MonacoWorkspaceEditor } from './MonacoWorkspaceEditor';
import { GitReview } from './GitReview';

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
      const view = await fetchWorkspaceEditView(projectId,run.trim(),checkout.trim());
      if (workspaceId && view.snapshot.workspaceId !== workspaceId) throw new Error('workspace');
      setLoaded({run:run.trim(),view});
    } catch {
      setError('체크아웃을 열지 못했습니다. 프로젝트와 작업공간, 실행 번호를 확인하세요.');
    } finally { setBusy(false); }
  };
  return <div style={{overflow:'auto',height:'100%'}}>
    <form onSubmit={open}>
      <label>실행 번호 <input required value={run} disabled={busy} onChange={e => setRun(e.target.value)} /></label>
      <label>체크아웃 번호 <input required value={checkout} disabled={busy} onChange={e => setCheckout(e.target.value)} /></label>
      <button disabled={busy || !projectId}>체크아웃 열기</button>
    </form>
    {error && <p role="alert">{error}</p>}
    <GitReview projectId={projectId} proposed={proposed}/>
    {loaded && <MonacoWorkspaceEditor key={loaded.run + loaded.view.checkoutId + loaded.view.revision}
      projectId={projectId} workspaceId={loaded.view.snapshot.workspaceId} runId={loaded.run}
      checkoutId={loaded.view.checkoutId} initialView={loaded.view} currentRevision={loaded.view.revision}
      currentSha256={loaded.view.sha256} onProposed={setProposed}/>}
  </div>;
}
