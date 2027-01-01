import React, { useEffect, useState } from 'react';
import type { RemoteGitView } from '../../../../../packages/contracts-ts/src';
import { applyWorkspaceGit, fetchWorkspaceGit, reconcileWorkspaceGit, voteWorkspaceGit } from '@/shared/api/workspaceGit';
import { GIT_UNCONFIRMED, gitProblem } from '@/shared/api/gitProblem';
import { sessionOwner } from '@/shared/api/sessionOwner';
import { Button } from '@/shared/ui/Button';
import { rejectSingle } from '@/shared/api/approvalConfirmation';
import { useApprovalModeUnread } from '@/shared/api/approvalMode';
import { SINGLE_OPERATOR_LABEL, singleOperatorFacts } from '@/shared/api/singleOperator';
import { ApprovalModeHold } from '@/features/approvals/ApprovalModeNotice';
import { SingleDecision, SingleOperatorApproval } from '@/features/approvals/SingleOperatorApproval';

/** What a Git proposal would write: the same words before and after the approval login. */
export function GitProposal({ view, scrolls = false }: { view: RemoteGitView; scrolls?: boolean }) {
  return <>
      <p>{view.proposal.requesterId} · {view.proposal.mode} · {view.proposal.repository} / {view.proposal.branch}</p>
      <p>기준 커밋 <code>{view.proposal.commit}</code> · 체크아웃 {view.proposal.checkoutId} · 버전 {view.proposal.expectedRevision}</p>
      <p>스냅샷 SHA-256 <code>{view.proposal.snapshotSha256}</code> · 만료 {view.expiresAt}</p>
      <details><summary>대상 파일 {view.snapshot.files.length}개</summary>
        {view.snapshot.files.map(file => <details key={file.path}>
          <summary>{file.path} · {file.sizeBytes} B · {file.sha256}</summary>
          <pre {...(scrolls && { tabIndex: 0, role: 'group', 'aria-label': file.path })}>{new TextDecoder().decode(Uint8Array.from(atob(file.dataBase64), c => c.charCodeAt(0)))}</pre>
        </details>)}
      </details>
  </>;
}

export function GitReview({ projectId, proposed }: {projectId: string; proposed?: RemoteGitView}) {
  const owner = sessionOwner();
  const storageKey = owner && `workspace-git:${JSON.stringify([owner, projectId])}`;
  const [id, setId] = useState('');
  const [view, setView] = useState<RemoteGitView>();
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const sequence = React.useRef(0);
  async function perform(operationId: string, action = () => fetchWorkspaceGit(projectId, operationId)) {
    const request = ++sequence.current;
    setBusy(true);
    setError('');
    try {
      const result = await action();
      if (sequence.current !== request) return;
      if (result.projectId !== projectId || result.operationId !== operationId ||
          result.proposal.operationId !== operationId || result.proposal.projectId !== projectId ||
          result.proposal.runId !== result.runId || (singleOperatorFacts(result) === null && result.requiredApprovals !== 2) ||
          (result.phase === 'completed' && !/^[a-f0-9]{40}$/.test(result.result?.commit ?? ''))) {
        throw new Error('scope');
      }
      setView(result);
      setId(operationId);
      try { if (storageKey) sessionStorage.setItem(storageKey, operationId); } catch { /* Manual lookup remains available. */ }
    } catch (reason) {
      if (sequence.current === request) {
        setView(undefined);
        setError(gitProblem(reason));
      }
    } finally {
      if (sequence.current === request) setBusy(false);
    }
  }
  useEffect(() => {
    setView(undefined);
    let restored = proposed?.operationId;
    if (!restored) {
      try { restored = (storageKey && sessionStorage.getItem(storageKey)) || ''; } catch { restored = ''; }
    }
    setId(restored);
    if (restored) void perform(restored);
    return () => { sequence.current++; };
  }, [projectId, storageKey, proposed?.operationId]);
  const modeUnread = useApprovalModeUnread();
  const approvals = new Set(view?.votes.filter(v => v.decision === 'approve').map(v => v.actorId)).size;
  const single = view ? singleOperatorFacts(view) : null;
  const mayApply = single ? single.operatorDecision?.decision === 'approve' : approvals >= 2;
  return <section data-testid="workspace-git-operation" aria-label="원격 Git 작업 상태">
    <form onSubmit={event => {event.preventDefault(); void perform(id.trim());}}>
      <label>Git 제안 번호 <input value={id} disabled={busy} required onChange={event => setId(event.target.value)} /></label>
      <Button type="submit" size="sm" variant="secondary" disabled={busy || !id.trim()}>Git 제안 열기</Button>
    </form>
    {error && <p role="alert">{error}</p>}
    {view && view.projectId === projectId && view.operationId === id.trim() && <>
      <p>제안 <code data-testid="git-id">{view.operationId}</code> · <span data-testid="workspace-git-phase">{view.phase}</span> · {single ? SINGLE_OPERATOR_LABEL : <>승인 {approvals}/2</>}</p>
      {single && <SingleDecision facts={single} />}
      <GitProposal view={view} />
      {view.phase === 'pending' && <>
        {single && !single.operatorDecision && <>
          <SingleOperatorApproval key={single.requestId} target={{ kind: 'git', projectId, operationId: view.operationId }} facts={single}
            digest={view.contentDigest} expiresAt={view.expiresAt} reviewed />
          <Button size="sm" variant="secondary" disabled={busy} onClick={() => perform(view.operationId, () =>
            rejectSingle({ kind: 'git', projectId, operationId: view.operationId }, view.contentDigest) as Promise<RemoteGitView>)}>
            Git 제안 거절
          </Button>
        </>}
        {!single && <ApprovalModeHold />}
        {!single && (['approve','reject'] as const).map(decision =>
          <Button size="sm" variant="secondary" key={decision} disabled={busy || decision === 'approve' && modeUnread} onClick={() => perform(view.operationId, () =>
            voteWorkspaceGit(projectId,view.operationId,view.contentDigest,decision))}>
            {decision === 'approve' ? 'Git 제안 승인' : 'Git 제안 거절'}
          </Button>)}
        <Button size="sm" variant="secondary" disabled={busy || !mayApply} onClick={() => perform(view.operationId,
          () => applyWorkspaceGit(projectId,view.operationId))}>Git 제안 적용</Button>
      </>}
      {view.phase === 'dispatched' && <>
        <p role="status" data-testid="git-unconfirmed">{GIT_UNCONFIRMED}</p>
        <Button size="sm" variant="secondary" disabled={busy} onClick={() => perform(view.operationId,
          () => reconcileWorkspaceGit(projectId,view.operationId))}>원격 Git 결과 확인</Button>
      </>}
      {view.phase === 'completed' && <p>원격 커밋 <code data-testid="git-result">{view.result?.commit}</code></p>}
    </>}
  </section>;
}
