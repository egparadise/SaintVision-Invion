import { useEffect, useState } from 'react';
import { ApprovalDetail, type ApprovalDetailProps } from './ApprovalDetail';
import { ApprovalTimeError } from '@/shared/api/serverClock';
import { ResumeChanges } from './ResumeChanges';
import type { ResumeApprovalChanges } from '../../../../../packages/contracts-ts/src';
import { fetchApprovalReview, fetchResumeChanges, isBuildReviewSummary, reviewIdentity, reviewedAction, type ApprovalReview } from '@/shared/api/approvalReview';

/** Nobody votes on these any more, so nothing is being held back when the review is not served. */
const SETTLED: ReadonlySet<unknown> = new Set(['approved', 'dispatched', 'expired', 'rejected']);

/** What exactly would run: the same words before and after the approval login. */
/** `scrolls`: a long command scrolls inside its own box there, so the keyboard has to reach it. */
export function ReviewedWorkload({ review, scrolls = false }: { review: ApprovalReview; scrolls?: boolean }) {
  return isBuildReviewSummary(review.workload) ? <dl data-testid="build-review-summary">
        <dt>Build target</dt><dd>{review.workload.target}</dd>
        <dt>Policy profile</dt><dd>{review.workload.profileId} v{review.workload.profileVersion}</dd>
        <dt>Source revision</dt><dd>{review.workload.sourceRevision}</dd>
        <dt>Context digest</dt><dd><code>{review.workload.contextDigest}</code></dd>
        <dt>Dockerfile digest</dt><dd><code>{review.workload.dockerfileDigest}</code></dd>
        <dt>Network mode</dt><dd>{review.workload.networkMode}</dd>
        <dt>Cache mode</dt><dd>{review.workload.cacheMode}</dd>
        <dt>Secret use</dt><dd>{review.workload.usesSecrets ? `yes (${review.workload.secretCount})` : 'no (0)'}</dd>
      </dl> :
        <pre {...(scrolls && { tabIndex: 0, role: 'group', 'aria-label': '실행할 명령과 입력' })} style={{ whiteSpace: 'pre-wrap', overflowWrap: 'anywhere' }}>{JSON.stringify(review.workload.command, null, 2)}</pre>;
}

export function ApprovalReviewPanel(props: ApprovalDetailProps) {
  const identity = reviewIdentity(props.approval);
  const [loaded, setLoaded] = useState<{ identity: string; review: ApprovalReview; changes: ResumeApprovalChanges | null } | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [reload, setReload] = useState(0);
  useEffect(() => {
    let active = true;
    setLoaded(null); setError(null);
    fetchApprovalReview(props.approval).then(async review => {
      // A resume may run corrected files: nobody approves before seeing what the server compared.
      const changes = await fetchResumeChanges(review);
      if (active) setLoaded({ identity, review, changes });
    }).catch(() => { if (active) setError('검토 내용을 확인하지 못했습니다. 승인이 보류됩니다.'); });
    return () => { active = false; };
  }, [identity, props.currentUserId, reload]);
  const review = loaded?.identity === identity ? loaded.review : null;
  const workload = review?.workload;
  const approval = review && workload ? (isBuildReviewSummary(workload)
    ? { ...props.approval,
        command: `build target=${workload.target} profile=${workload.profileId}@${workload.profileVersion} sourceRevision=${workload.sourceRevision}`,
        riskLevel: review.riskLevel,
        workspaceId: undefined, target: workload.target }
    : { ...props.approval, command: JSON.stringify(workload.command), riskLevel: review.riskLevel,
        workspaceId: workload.workspaceId, target: workload.workspaceId })
    : { ...props.approval, command: undefined, riskLevel: undefined };
  const approve: ApprovalDetailProps['onApprove'] = async (...decision) => {
    try {
      await props.onApprove(...decision);
    } catch (problem) {
      if (!(problem instanceof ApprovalTimeError)) throw problem;
      setLoaded(null); setReload(n => n + 1); // Nothing was sent: the review starts again.
    }
  };
  return <section>
    {error && SETTLED.has(props.approval.status)
      ? <p role="status" data-testid="approval-settled-notice">처리가 끝난 승인 요청이라 더 결정할 것이 없습니다. 검토 내용은 불러오지 못했습니다.</p>
      : error ? <p role="alert">{error} <button onClick={() => { setLoaded(null); setReload(n => n + 1); }}>다시 조회</button></p>
      : !review && <p role="status">승인할 작업 내용을 조회하고 있습니다.</p>}
    {review && <div>
      <h3>승인할 작업 스냅샷</h3>
      <p>명령은 인자 배열 그대로 표시됩니다. 작업·정책 결속은 서버가 검증합니다.</p>
      <ReviewedWorkload review={review} />
      {loaded?.changes && <ResumeChanges changes={loaded.changes} />}
      <p>정책 다이제스트: <code>{review.policyDigest}</code></p>
    </div>}
    <ApprovalDetail {...props} onApprove={approve} changesShownAbove={Boolean(review && loaded?.changes)} approval={approval} reviewedAction={review ? reviewedAction(review) : undefined} />
  </section>;
}
