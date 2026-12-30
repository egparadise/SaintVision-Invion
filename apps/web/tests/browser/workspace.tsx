import '../../src/index.css';
import { createRoot } from 'react-dom/client';
import { useEffect, useState } from 'react';
import { ConnectedWorkspaceEditor } from '@/features/editor/ConnectedWorkspaceEditor';
import { RunDetail } from '@/features/runs/RunDetail';
import { setAuthToken } from '@/shared/api/client';
import { fetchObservedRuns } from '@/shared/api/runApprovalObservation';
import type { RunItem } from '@/contracts/types';

type Context = {token:string; projectId:string; runId:string; workspaceId:string; editor:boolean};
function LiveRun({projectId, runId}: Pick<Context,'projectId'|'runId'>) {
  const [run,setRun] = useState<RunItem>();
  const refresh = () => {void fetchObservedRuns(projectId).then(items => setRun(items.find(item => item.id === runId)));};
  useEffect(refresh,[projectId,runId]);
  return run ? <RunDetail run={run} onBack={() => history.back()} onRefreshRun={refresh}/> : null;
}
const root = createRoot(document.getElementById('root')!);
(window as any).openLiveWorkspace = ({token,projectId,runId,workspaceId,editor}:Context) => {
  setAuthToken(token);
  root.render(editor ? <ConnectedWorkspaceEditor projectId={projectId} runId={runId} workspaceId={workspaceId}/>
    : <LiveRun projectId={projectId} runId={runId}/>);
};
