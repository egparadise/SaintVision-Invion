import '../../src/index.css';
import { createRoot } from 'react-dom/client';
import { useEffect, useState } from 'react';
import { ConnectedWorkspaceEditor } from '@/features/editor/ConnectedWorkspaceEditor';
import { RunDetail } from '@/features/runs/RunDetail';
import { setAuthToken } from '@/shared/api/client';
import { ApprovalCenter } from '@/features/approvals/ApprovalCenter';
import { approveReviewed } from '@/shared/api/approvalReview';
import { fetchObservedApprovals, fetchObservedRuns } from '@/shared/api/runApprovalObservation';
import type { ApprovalItem, RunItem } from '@/contracts/types';

type Context = {token:string; projectId:string; runId:string; workspaceId:string; editor:boolean; result?:boolean; approver?:string};
function LiveRun({projectId, runId, onOpenEditor}: Pick<Context,'projectId'|'runId'> & {onOpenEditor?: () => void}) {
  const [run,setRun] = useState<RunItem>();
  const refresh = () => {void fetchObservedRuns(projectId).then(items => setRun(items.find(item => item.id === runId)));};
  useEffect(refresh,[projectId,runId]);
  return run ? <RunDetail run={run} onBack={() => history.back()} onRefreshRun={refresh} onOpenEditor={onOpenEditor}/> : null;
}
function LiveApprovals({projectId, approver}: {projectId:string; approver:string}) {
  const [items,setItems] = useState<ApprovalItem[]>([]);
  const refresh = async () => setItems(await fetchObservedApprovals(projectId));
  useEffect(() => {void refresh();},[projectId]);
  return <ApprovalCenter approvals={items} currentUserId={approver} onReject={async () => undefined}
    onApprove={async (id,_nonce,shown) => {
      await approveReviewed(items.find(item => item.id === id)!,shown);
      await refresh();
    }}/>;
}
function LiveResult(context: Pick<Context,'projectId'|'runId'>) {
  const [editing,setEditing] = useState(false);
  return editing ? <ConnectedWorkspaceEditor {...context} workspaceId=""/>
    : <LiveRun {...context} onOpenEditor={() => setEditing(true)}/>;
}
const root = createRoot(document.getElementById('root')!);
(window as any).openLiveWorkspace = ({token,projectId,runId,workspaceId,editor,result,approver}:Context) => {
  setAuthToken(token);
  if (approver) { root.render(<LiveApprovals projectId={projectId} approver={approver}/>); return; }
  if (result) { root.render(<LiveResult projectId={projectId} runId={runId}/>); return; }
  root.render(editor ? <ConnectedWorkspaceEditor projectId={projectId} runId={runId} workspaceId={workspaceId}/>
    : <LiveRun projectId={projectId} runId={runId}/>);
};
