import { useCallback, useEffect, useRef, useState, type ReactNode } from 'react';
import type { ApprovalLoginResult } from '../../../../../packages/contracts-ts/src';
import { IMPACT, REASON_LABEL } from '@/features/admin/ContainmentApprovalPanel';
import { OPERATION_LABEL } from '@/features/admin/ContainmentProgress';
import { ReviewedWorkload } from '@/features/approvals/ApprovalReviewPanel';
import { ResumeChanges } from '@/features/approvals/ResumeChanges';
import { clockText, minutesText, singleFailure, useSecondTick } from '@/features/approvals/SingleOperatorApproval';
import { GitProposal } from '@/features/editor/GitReview';
import {
  approveConfirmed, ChangedRequestError, finishLoginCheck, readAsApproved, readConfirmation, type Confirmation, type ConfirmationContent,
} from '@/shared/api/approvalConfirmation';
import { ApiError, generateTraceId } from '@/shared/api/client';
import { onServerClockChange, requireServerTime, serverClockDoubt, serverNow } from '@/shared/api/serverClock';
import { SINGLE_OPERATOR_LABEL } from '@/shared/api/singleOperator';
import { Button } from '@/shared/ui/Button';
import { APPROVED_CONTAINMENT_KEY, exchangeApprovalCode, takeApprovalLogin, UsedApprovalLoginError, type TakenApprovalLogin } from './approvalLogin';

type Phase =
  | { name: 'signing-in' }
  | { name: 'reading' }
  | { name: 'review' | 'sending'; shown: Confirmation }
  /** The decision was sent and no usable answer came. */
  | { name: 'unconfirmed'; shown: Confirmation; /** The login cannot read the request any more. */ ended?: boolean }
  | { name: 'done'; shown: Confirmation }
  | { name: 'measured'; result: ApprovalLoginResult }
  /** Nothing was approved. */
  | { name: 'stopped'; reason: string }
  /** This page no longer knows. */
  | { name: 'over'; reason: string };

const HEADING: Record<Phase['name'], string> = {
  'signing-in': '승인 로그인을 확인하고 있습니다', reading: '승인할 내용을 불러오고 있습니다',
  review: '마지막 확인: 이 내용을 승인할까요?', sending: '승인을 보내고 있습니다',
  unconfirmed: '승인됐는지 아직 모릅니다', done: '승인했습니다',
  measured: '승인 로그인 확인 결과', stopped: '승인하지 않았습니다', over: '이 화면에서는 더 할 수 없습니다',
};

/** A refusal is an answer: nothing was approved by it. Anything else leaves the outcome open. */
const isRefusal = (error: unknown) => error instanceof ApiError && error.problem.status < 500 &&
  ![408, 429].includes(error.problem.status) && error.problem.status >= 400;

const NEXT: Record<ConfirmationContent['kind'], string> = {
  run: '아직 실행되지 않았습니다. 포털에 다시 로그인한 뒤, 작업을 준비한 사람이 시작을 눌러야 실행됩니다.',
  containment: '아직 적용되지 않았습니다. 포털에 다시 로그인해 운영 조작 승인 화면에서 이 요청을 열고 실행을 누르세요.',
  git: '아직 원격에 적용되지 않았습니다. 포털에 다시 로그인한 뒤, 제안한 사람이 적용을 눌러야 올라갑니다.',
  document: '문서를 승인했습니다. 실제 작업은 이 문서를 등록한 도구에서 이어서 합니다.',
};

function Rows({ items }: { items: Array<[string, ReactNode]> }) {
  return <dl className="approval-confirm-rows">{items.map(([name, value]) => <div key={name}><dt>{name}</dt><dd>{value}</dd></div>)}</dl>;
}

function Content({ content }: { content: ConfirmationContent }) {
  if (content.kind === 'run') {
    const { review, changes } = content;
    return <>
      <Rows items={[
        ['종류', '작업 실행'], ['위험 등급', review.riskLevel], ['실행 번호', <code>{review.approval.runId}</code>],
        ...('workspaceId' in review.workload ? [['작업공간', <code>{review.workload.workspaceId}</code>] as [string, ReactNode]] : []),
      ]} />
      <p>실행할 명령과 입력:</p>
      <ReviewedWorkload review={review} scrolls />
      {changes && <ResumeChanges changes={changes} />}
    </>;
  }
  if (content.kind === 'containment') {
    const { approval } = content;
    return <Rows items={[
      ['종류', '운영 조작'], ['조작', OPERATION_LABEL[approval.operation]],
      ['대상', approval.nodeId === null ? '전체 기기' : <code>{approval.nodeId}</code>],
      ['실행하면', IMPACT[approval.operation]], ['사유', REASON_LABEL[approval.reasonCode]],
    ]} />;
  }
  if (content.kind === 'git') {
    return <><Rows items={[['종류', '원격 Git 작업']]} /><GitProposal view={content.view} scrolls /></>;
  }
  return <>
    <Rows items={[['종류', '운영 문서'], ['문서 번호', <code>{content.view.documentId}</code>]]} />
    <p>문서 원문:</p>
    <pre tabIndex={0} role="group" aria-label="문서 원문">{content.view.document}</pre>
  </>;
}

function Measured({ result }: { result: ApprovalLoginResult }) {
  return <>
    <p role="status" data-testid="login-check-result" data-passed={result.passed}>
      <strong>{result.passed ? '통과했습니다.' : '통과하지 못했습니다.'}</strong>
      {result.passed ? ' 비밀번호와 일회용 번호로 방금 로그인한 것을 서버가 확인했습니다.'
        : ' 비밀번호와 일회용 번호로 방금 로그인했다는 것을 서버가 확인하지 못했습니다. 로그인 서버의 승인 로그인 설정을 확인한 뒤 새로 시작하세요.'}
    </p>
    <Rows items={[
      ['확인 번호', <code>{result.measurementId}</code>], ['로그인 클라이언트', <code>{result.clientId}</code>],
      ['로그인한 시각', result.authTime === null ? '받지 못함' : `${new Date(result.authTime * 1000).toLocaleString('ko-KR')} (${result.authTime})`],
      ['로그인 방법', result.amr.length ? <code>{result.amr.join(', ')}</code> : '받지 못함'],
      ['결과 해시', <code>{result.resultSha256}</code>],
    ]} />
    <p>승인 방식은 바뀌지 않았고, 승인된 작업도 없습니다. 켜기 문서에 넣을 확인 번호와 결과 해시를 지금 적어 두세요. 이 화면을 새로고치면 다시 볼 수 없습니다.</p>
  </>;
}

/**
 * The page the approval login comes back to. It stands apart from the portal: it has the approval's token, in memory
 * only, and no portal session. Nothing is approved until the operator presses the button under the same content.
 */
export function ApprovalCallback() {
  const [phase, setPhase] = useState<Phase>({ name: 'signing-in' });
  const [problem, setProblem] = useState('');
  const tx = useRef<TakenApprovalLogin | null>(null);
  const token = useRef<string | null>(null);
  const key = useRef('');
  const sends = useRef(0);
  const seen = useRef<Confirmation | null>(null);
  /** The page was left: whatever still arrives changes nothing. */
  const gone = useRef(false);
  const started = useRef(false);
  const working = useRef(false);
  const name = useRef<Phase['name']>('signing-in');
  name.current = phase.name;
  const heading = useRef<HTMLHeadingElement>(null);
  useSecondTick();

  const stop = useCallback((reason: string, ending: 'stopped' | 'over' = 'stopped') => {
    token.current = null;
    setPhase({ name: ending, reason } as Phase);
  }, []);

  /**
   * The approval was sent and its outcome is not known. The server lets a login read its request only until it has
   * approved it, so a refusal now may well mean that it was approved: only the portal can tell.
   */
  const unconfirmed = useCallback((error: unknown) => {
    const ended = isRefusal(error);
    if (ended) token.current = null;
    setPhase({ name: 'unconfirmed', shown: seen.current!, ended });
  }, []);

  /** Shows the request as it is now. After a lost answer this is also how the outcome is learned. */
  const read = useCallback(async () => {
    if (working.current || !tx.current || !token.current) return;
    working.current = true;
    const sent = sends.current > 0;
    setProblem('');
    try {
      const shown = await readConfirmation(tx.current, token.current);
      if (gone.current) return;
      seen.current = shown;
      const decision = shown.facts.operatorDecision?.decision;
      if (decision === 'approve' && !readAsApproved(tx.current, shown)) {
        const reason = '서버가 준 결정과 요청의 상태가 서로 맞지 않습니다. 포털에서 요청의 상태를 확인하세요.';
        if (!sent) { stop(reason, 'over'); return; }
        unconfirmed(null);
        setProblem(reason);
      } else if (decision === 'approve') {
        token.current = null;
        setPhase({ name: 'done', shown });
      } else if (decision) stop('이 요청은 이미 거절됐습니다.');
      else setPhase({ name: 'review', shown });
    } catch (error) {
      if (gone.current) return;
      if (sent && isRefusal(error)) unconfirmed(error);
      else if (!sent && (error instanceof ChangedRequestError || isRefusal(error))) stop(singleFailure(error, '승인할 내용을 볼 수 없습니다.'));
      else setProblem(singleFailure(error, '승인할 내용을 불러오지 못했습니다.'));
    } finally {
      working.current = false;
    }
  }, [stop, unconfirmed]);

  useEffect(() => {
    if (started.current) return; // The login comes back with a code that works once.
    started.current = true;
    void (async () => {
      try {
        const taken = takeApprovalLogin();
        tx.current = taken;
        key.current = generateTraceId();
        const received = await exchangeApprovalCode(taken);
        if (gone.current) return;
        if (taken.target.kind === 'measurement') {
          const result = await finishLoginCheck(taken.target.measurementId, received);
          if (!gone.current) setPhase({ name: 'measured', result });
          return;
        }
        token.current = received;
        name.current = 'reading';
        setPhase({ name: 'reading' });
        await read();
      } catch (error) {
        if (gone.current) return;
        stop(singleFailure(error, '승인 로그인을 확인하지 못했습니다.'), error instanceof UsedApprovalLoginError ? 'over' : 'stopped');
      }
    })();
  }, [read, stop]);

  useEffect(() => {
    const leave = () => {
      if (gone.current || ['done', 'measured', 'stopped', 'over'].includes(name.current)) return;
      gone.current = true;
      stop('이 화면을 떠나 승인 로그인이 끝났습니다. 포털에서 요청의 상태를 확인하세요.', 'over');
    };
    window.addEventListener('pagehide', leave); // The back button may bring this very page back, token and all.
    return () => window.removeEventListener('pagehide', leave);
  }, [stop]);

  // A PC that slept or a window that was away: the time and the request are read again before anything can be sent.
  useEffect(() => onServerClockChange(() => {
    if (serverClockDoubt() && name.current === 'review') void read();
  }), [read]);

  useEffect(() => { heading.current?.focus(); }, [phase.name]);
  useEffect(() => { document.title = `${HEADING[phase.name]} · SaintVision`; }, [phase.name]);

  const shown = 'shown' in phase ? phase.shown : null;
  const endsAt = shown && tx.current ? [tx.current.confirmBy, shown.expiresAt].sort((a, b) => Date.parse(a) - Date.parse(b))[0] : '';
  const left = Date.parse(endsAt) - serverNow();
  const trusted = serverClockDoubt() === 0;
  const canApprove = phase.name === 'review' && trusted && left > 0;

  const approve = async () => {
    if (working.current || phase.name !== 'review' || !tx.current || !token.current) return;
    working.current = true;
    setProblem('');
    try {
      requireServerTime(endsAt);
    } catch (error) {
      working.current = false;
      setProblem(singleFailure(error, ''));
      return;
    }
    setPhase({ name: 'sending', shown: phase.shown });
    sends.current += 1;
    try {
      await approveConfirmed(tx.current, phase.shown, token.current, key.current);
      if (gone.current) return;
      token.current = null;
      if (phase.shown.content.kind === 'containment') {
        try { sessionStorage.setItem(APPROVED_CONTAINMENT_KEY, phase.shown.content.approval.approvalId); } catch { /* It can be opened by its number. */ }
      }
      setPhase({ name: 'done', shown: phase.shown });
    } catch (error) {
      if (gone.current) return;
      // A second sending can be refused because the first one, whose answer was lost, was carried out.
      if (isRefusal(error) && sends.current === 1) stop(singleFailure(error, '서버가 승인을 거절했습니다.'));
      else unconfirmed(error);
    } finally {
      working.current = false;
    }
  };

  const measuring = phase.name === 'measured' || tx.current?.target.kind === 'measurement';
  return <main className="approval-confirm" data-testid="approval-confirm" data-phase={phase.name}>
    <h1 ref={heading} tabIndex={-1}>{measuring && phase.name === 'stopped' ? '승인 로그인 확인을 마치지 못했습니다' : HEADING[phase.name]}</h1>
    {(phase.name === 'stopped' || phase.name === 'over') && <p role="alert" data-testid="approval-confirm-stopped">{phase.reason}</p>}
    {phase.name === 'measured' && <Measured result={phase.result} />}
    {shown && <>
      <p data-testid="approval-confirm-mode"><strong>{SINGLE_OPERATOR_LABEL}</strong></p>
      {phase.name === 'done' && <p role="status" data-testid="approval-confirm-next">{NEXT[shown.content.kind]}</p>}
      {phase.name === 'unconfirmed' && <p role="alert">
        승인을 보냈지만 결과를 확인하지 못했습니다. 이미 승인됐을 수 있습니다.{' '}
        {phase.ended ? '이 승인 로그인으로는 더 확인할 수 없습니다. 포털에 다시 로그인해 요청의 상태를 보세요.'
          : '아래에서 상태를 다시 확인하세요. 다시 확인해도 두 번 승인되지 않습니다. 확인되지 않으면 포털에 다시 로그인해 요청의 상태를 보세요.'}
      </p>}
      <section aria-label="승인할 내용">
        <Content content={shown.content} />
        <p>내용 해시: <code data-testid="approval-confirm-digest">{shown.digest}</code></p>
      </section>
      {phase.name === 'review' && (trusted && left <= 0
        ? <p role="alert">확인 시간이 지나 승인할 수 없습니다. 포털로 돌아가 승인 로그인을 다시 하세요.</p>
        : <p>남은 확인 시간: <strong>{trusted ? minutesText(left) : '다시 확인하는 중'}</strong> ({clockText(endsAt)}까지)</p>)}
    </>}
    {phase.name === 'review' && <p>이 단추를 눌러도 바로 실행되지는 않습니다. 승인 뒤 포털이나 등록 도구에서 실행을 따로 진행해야 합니다.</p>}
    {problem && <p role="alert" data-testid="approval-confirm-problem">{problem}</p>}
    <div className="approval-confirm-actions">
      {(phase.name === 'review' || phase.name === 'sending') && (
        <Button variant="primary" size="md" data-testid="approval-confirm-approve" disabled={!canApprove} onClick={() => void approve()}>
          {phase.name === 'sending' ? '보내는 중' : '이 내용을 승인합니다'}
        </Button>
      )}
      {((phase.name === 'unconfirmed' && !phase.ended) || (problem && ['reading', 'review'].includes(phase.name))) && (
        <Button variant="primary" size="md" data-testid="approval-confirm-reread" onClick={() => void read()}>
          {phase.name === 'unconfirmed' ? '승인 상태 다시 확인' : '내용 다시 불러오기'}
        </Button>
      )}
      {phase.name !== 'sending' && <a href="/" data-testid="approval-confirm-leave">
        {phase.name === 'review' ? '승인하지 않고 포털로 돌아가기' : '포털로 돌아가 로그인하기'}
      </a>}
    </div>
  </main>;
}
