import { useRef, useState } from 'react';
import type { ApprovalModeView, SingleDocumentView } from '../../../../../packages/contracts-ts/src';
import { goToApprovalLogin } from '@/features/auth/approvalLogin';
import { ApprovalModeHold } from '@/features/approvals/ApprovalModeNotice';
import { SingleDecision, SingleOperatorApproval, singleFailure } from '@/features/approvals/SingleOperatorApproval';
import { fetchSingleDocument, fetchUseProof, isSingleDocument, rejectSingle, startLoginCheck } from '@/shared/api/approvalConfirmation';
import { approvalModeFailure, approvalModeUnread, readApprovalMode, useApprovalMode } from '@/shared/api/approvalMode';
import { ApiError } from '@/shared/api/client';
import { isValidUuid } from '@/shared/api/containment';
import { SINGLE_OPERATOR_LABEL, singleOperatorFacts } from '@/shared/api/singleOperator';
import { Button } from '@/shared/ui/Button';
import { saveBlob } from '@/shared/utils/saveBlob';

interface Props {
  actor: string | null;
  onLeave?: typeof goToApprovalLogin;
}

/** A document of the installation, approved on its text. It is registered elsewhere; this only opens and decides it. */
function SingleDocuments({ actor }: { actor: string | null }) {
  const [id, setId] = useState('');
  const [view, setView] = useState<SingleDocumentView | null>(null);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const request = useRef(0);
  const perform = async (work: () => Promise<SingleDocumentView>) => {
    const mine = ++request.current;
    setBusy(true);
    setError('');
    try {
      const next = await work();
      if (request.current === mine) setView(next);
    } catch (cause) {
      if (request.current === mine) { setView(null); setError(singleFailure(cause, '문서를 처리하지 못했습니다.')); }
    } finally {
      if (request.current === mine) setBusy(false);
    }
  };
  const facts = view && singleOperatorFacts(view);
  return <section aria-label="운영 문서 승인" data-testid="single-documents">
    <h4>운영 문서 승인</h4>
    <p>노드 창설이나 인증서 발급처럼 도구로 등록한 문서를 원문으로 확인하고 승인합니다. 여기서 문서를 등록하거나 고칠 수는 없습니다. 도구가 등록할 때 보여 준 documentId를 넣으세요. requestId가 아닙니다.</p>
    <form className="single-approval-actions" onSubmit={(event) => { event.preventDefault(); setView(null); void perform(() => fetchSingleDocument(id.trim())); }}>
      <label>문서 번호 (documentId) <input data-testid="single-document-id" value={id} disabled={busy} autoComplete="off" spellCheck={false}
        onChange={(event) => setId(event.target.value)} /></label>
      <Button type="submit" size="sm" variant="secondary" data-testid="single-document-open" disabled={!actor || busy || !isValidUuid(id.trim())}>문서 열기</Button>
    </form>
    {error && <p role="alert">{error}</p>}
    {view && facts && <div data-testid="single-document">
      <p>문서 번호 <code>{view.documentId}</code></p>
      <pre tabIndex={0} role="group" aria-label="문서 원문">{view.document}</pre>
      <p>내용 해시: <code>{view.contentDigest}</code></p>
      {facts.operatorDecision ? <>
        <SingleDecision facts={facts} />
        {facts.operatorDecision.decision === 'approve' && <UseProof key={view.documentId} view={view} />}
      </> : <>
        <SingleOperatorApproval key={facts.requestId} target={{ kind: 'document', documentId: view.documentId }} facts={facts}
          digest={view.contentDigest} expiresAt={view.expiresAt} reviewed />
        <Button size="sm" variant="secondary" data-testid="single-document-reject" disabled={busy} onClick={() => void perform(async () => {
          const answer = await rejectSingle({ kind: 'document', documentId: view.documentId }, view.contentDigest) as SingleDocumentView;
          if (!isSingleDocument(answer, view.documentId) || answer.contentDigest !== view.contentDigest) throw new Error('결정 응답이 화면의 문서와 다릅니다.');
          return answer;
        })}>문서 거절</Button>
      </>}
    </div>}
  </section>;
}

/** Only an issuance plan has a proof, and only after the tool has used its approval; until then the server refuses. */
function UseProof({ view }: { view: SingleDocumentView }) {
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState<{ failed: boolean; text: string } | null>(null);
  const save = async () => {
    setBusy(true);
    setMessage(null);
    try {
      saveBlob(new Blob([await fetchUseProof(view)], { type: 'application/json' }), 'proof.json');
      setMessage({ failed: false, text: 'proof.json 저장을 시작했습니다. 브라우저의 내려받기 폴더에서 확인하고, 내용을 고치지 말고 그대로 옮기세요.' });
    } catch (cause) {
      setMessage({ failed: true, text: cause instanceof ApiError && cause.problem.code === 'AUTH-0032'
        ? '서버가 제품 증명을 주지 않았습니다. 인증서 발급 계획인지, 도구에서 export-issuance를 마쳤는지 확인한 뒤 다시 누르세요.'
        : singleFailure(cause, '제품 증명을 받지 못했습니다.') });
    } finally { setBusy(false); }
  };
  return <div data-testid="use-proof">
    <p>인증서 발급 계획이면, 도구에서 export-issuance를 마친 뒤 제품 증명을 파일로 저장합니다. 다시 저장해도 승인을 다시 쓰지 않습니다.</p>
    <Button size="sm" variant="secondary" data-testid="use-proof-save" disabled={busy} onClick={() => void save()}>제품 증명 저장 (proof.json)</Button>
    {message && <p role={message.failed ? 'alert' : 'status'}>{message.text}</p>}
  </div>;
}

/** How this organisation approves, and a try-out of the separate login that changes nothing. */
export function ApprovalModePanel({ actor, onLeave = goToApprovalLogin }: Props) {
  const mode = useApprovalMode();
  const [view, setView] = useState<ApprovalModeView | null>(null);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const act = async (work: () => Promise<void>, otherwise: string) => {
    setBusy(true);
    setError('');
    try { await work(); } catch (cause) { setError(singleFailure(cause, otherwise)); } finally { setBusy(false); }
  };
  const read = async () => {
    setBusy(true);
    setError('');
    try { setView(await readApprovalMode()); } catch (cause) {
      if (!approvalModeUnread()) setError(`승인 방식을 읽지 못했습니다. ${approvalModeFailure(cause)}`); // Otherwise it is said above.
    } finally { setBusy(false); }
  };
  const single = mode === 'single-operator';
  return <div className="approval-mode" data-testid="approval-mode-panel" data-mode={mode ?? 'unknown'}>
    <h3>승인 방식</h3>
    <p role="status" data-testid="approval-mode-text">
      <strong>{mode === null ? '아직 확인하지 못했습니다' : single ? SINGLE_OPERATOR_LABEL : '두 사람 승인 (요청한 사람은 승인할 수 없음)'}</strong>
      {view && view.approvalMode === mode && ` · 변경 번호 ${view.approvalModeVersion} · ${view.changedAt ? `${new Date(view.changedAt).toLocaleString('ko-KR')}에 바뀜` : '바뀐 적 없음'}`}
    </p>
    <ApprovalModeHold />
    <p>승인 방식은 이 화면에서 바꿀 수 없습니다. 설치 담당이 도구로 바꿉니다.</p>
    <Button size="sm" variant="secondary" data-testid="approval-mode-read" disabled={!actor || busy}
      onClick={() => void read()}>승인 방식 다시 읽기</Button>
    <h4>승인 로그인 확인</h4>
    <p id="login-check-note">
      한 사람 승인에 쓸 로그인이 제대로 되는지 미리 해 봅니다. 비밀번호와 휴대전화의 일회용 번호로 로그인하면 서버가 결과를 보여 줍니다.
      승인 방식은 바뀌지 않고, 승인되는 작업도 없습니다. 이 화면을 떠나므로 끝난 뒤 포털에 다시 로그인합니다. 저장하지 않은 편집이 있으면 먼저 저장하세요.
    </p>
    {error && <p role="alert" data-testid="approval-mode-error">{error}</p>}
    <Button size="sm" variant="secondary" data-testid="login-check-start" aria-describedby="login-check-note" disabled={!actor || busy}
      onClick={() => void act(async () => {
        const start = await startLoginCheck();
        await onLeave({ target: { kind: 'measurement', measurementId: start.measurementId } },
          { nonce: start.login.nonce, expiresAt: start.expiresAt, login: start.login });
      }, '승인 로그인 확인을 시작하지 못했습니다.')}>승인 로그인 확인 시작</Button>
    {single && <SingleDocuments actor={actor} />}
  </div>;
}
