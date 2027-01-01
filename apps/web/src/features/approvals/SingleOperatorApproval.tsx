import { useEffect, useReducer, useRef, useState } from 'react';
import { goToApprovalLogin, type ApprovalTarget } from '@/features/auth/approvalLogin';
import { singleRefusal, startConfirmation } from '@/shared/api/approvalConfirmation';
import { useApprovalModeUnread } from '@/shared/api/approvalMode';
import { ApiError } from '@/shared/api/client';
import { problemText } from '@/shared/api/problemText';
import { requireServerTime, serverNow } from '@/shared/api/serverClock';
import { SINGLE_OPERATOR_LABEL, type SingleOperatorFacts } from '@/shared/api/singleOperator';
import { Button } from '@/shared/ui/Button';
import { ApprovalModeHold } from './ApprovalModeNotice';
import { useServerClock } from './useServerClock';

/** The screen's clock can be a second ahead of the server's. */
const AHEAD_MS = 1000;

export const minutesText = (ms: number): string => {
  const seconds = Math.max(0, Math.ceil(ms / 1000));
  return seconds >= 60 ? `${Math.floor(seconds / 60)}분 ${seconds % 60}초` : `${seconds}초`;
};
export const clockText = (at: string) => new Date(at).toLocaleTimeString('ko-KR');

/** Shows again every second what the server's clock says; the time left is never counted down. */
export function useSecondTick(): void {
  const [, tick] = useReducer((n: number) => n + 1, 0);
  useEffect(() => {
    const timer = setInterval(tick, 1000);
    return () => clearInterval(timer);
  }, []);
}

export function singleFailure(error: unknown, otherwise: string): string {
  return singleRefusal(error) ?? (error instanceof ApiError ? `${otherwise} ${problemText(error.problem)}`
    : error instanceof Error && error.message ? error.message : otherwise);
}

/** Who decided it, always as one person. */
export function SingleDecision({ facts }: { facts: SingleOperatorFacts }) {
  const decision = facts.operatorDecision;
  if (!decision) return null;
  const done = { approve: '승인함', reject: '거절함', protective: '바로 적용하기로 함' }[decision.decision];
  return <p data-testid="single-decision">
    {SINGLE_OPERATOR_LABEL}: 운영자 <code style={{ overflowWrap: 'anywhere' }}>{decision.operatorSubject}</code>이(가) {new Date(decision.decidedAt).toLocaleString('ko-KR')}에 {done}.
    {decision.selfRequested && ' 요청한 사람과 결정한 사람이 같습니다.'}
  </p>;
}

interface Props {
  target: Exclude<ApprovalTarget, { kind: 'measurement' }>;
  facts: SingleOperatorFacts;
  digest: string;
  expiresAt: string;
  /** What the operator has to have seen first is on the screen. */
  reviewed: boolean;
  /** Where the page goes; replaced only in tests. */
  onLeave?: typeof goToApprovalLogin;
}

/** The wait of one pending request and the way to its separate login. Nothing is approved here. */
export function SingleOperatorApproval({ target, facts, digest, expiresAt, reviewed, onLeave = goToApprovalLogin }: Props) {
  const { trusted, failed, retry } = useServerClock(undefined, true);
  const modeUnread = useApprovalModeUnread();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const busyRef = useRef(false);
  useSecondTick();
  useEffect(() => { // Back from the login without a reload: it can be started again.
    const back = (event: PageTransitionEvent) => { if (event.persisted) { busyRef.current = false; setBusy(false); } };
    window.addEventListener('pageshow', back);
    return () => window.removeEventListener('pageshow', back);
  }, []);
  const wait = Date.parse(facts.notBefore) + AHEAD_MS - serverNow();
  const left = Date.parse(expiresAt) - serverNow();
  const phase = !trusted ? 'unknown' : left <= 0 ? 'expired' : wait > 0 ? 'waiting' : 'ready';
  const words = {
    unknown: failed ? '서버에서 시간을 확인하지 못해 승인 로그인을 막아 두었습니다.' : '서버의 시간을 확인하고 있습니다.',
    expired: '요청을 쓸 수 있는 시간이 지났습니다. 새로 요청하세요.',
    waiting: '잘못 눌러 바로 실행되는 일을 줄이려고 기다리는 시간입니다. 지나면 승인 로그인을 할 수 있습니다.',
    ready: reviewed ? '기다리는 시간이 끝났습니다. 내용을 확인했으면 승인 로그인으로 가세요.' : '기다리는 시간이 끝났습니다. 실행할 내용을 불러와야 승인 로그인으로 갈 수 있습니다.',
  }[phase];

  const leave = async () => {
    if (busyRef.current) return;
    busyRef.current = true;
    setBusy(true);
    setError('');
    try {
      requireServerTime(expiresAt);
      const answer = await startConfirmation(target, facts.requestId);
      await onLeave({ target, requestId: facts.requestId, digest }, answer);
    } catch (cause) {
      setError(singleFailure(cause, '승인 로그인을 시작하지 못했습니다.'));
      busyRef.current = false;
      setBusy(false);
    }
  };

  return <div className="single-approval" data-testid="single-approval" data-phase={phase}>
    <p><strong>{SINGLE_OPERATOR_LABEL}</strong></p>
    <p role="status" data-testid="single-approval-phase">{words}</p>
    {phase === 'waiting' && <p>남은 기다림: <strong data-testid="single-approval-wait">{minutesText(wait)}</strong> ({clockText(facts.notBefore)}까지)</p>}
    {(phase === 'waiting' || phase === 'ready') && <p>이 요청은 {clockText(expiresAt)}까지 쓸 수 있습니다.</p>}
    <p id={`single-approval-note-${facts.requestId}`}>
      승인 로그인은 비밀번호와 휴대전화의 일회용 번호를 다시 묻습니다. 이 화면을 떠나 로그인한 뒤, 같은 내용을 한 번 더 보고 승인을 눌러야 승인이 끝납니다.
      승인만으로는 바로 실행되지 않으며, 그 뒤 포털에 다시 로그인해 다음 단계를 진행합니다. 저장하지 않은 편집이 있으면 먼저 저장하세요.
    </p>
    {error && <p role="alert" data-testid="single-approval-error">{error}</p>}
    <ApprovalModeHold />
    <div className="single-approval-actions">
      {failed && <Button size="sm" variant="secondary" onClick={retry}>시간 다시 확인</Button>}
      <Button variant="primary" size="md" data-testid="single-approval-login" disabled={modeUnread || phase !== 'ready' || !reviewed || busy}
        aria-describedby={`single-approval-note-${facts.requestId}`} onClick={() => void leave()}>
        {busy ? '승인 로그인으로 이동하는 중' : '승인 로그인으로 가기'}
      </Button>
    </div>
  </div>;
}
